import gzip
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hapa_language.target_mining import form_key, folded_key, ipa_key, one_edit, ingest, mine, finalize, query, spreadsheet_safe


class TargetMiningTests(unittest.TestCase):
    def test_normalization_preserves_contrasts(self):
        self.assertEqual(form_key('Café'), 'café')
        self.assertNotEqual(form_key('casino'), form_key('casinò'))
        self.assertEqual(folded_key('casinò'), 'casino')
        self.assertEqual(ipa_key('/ˈka.siː/'), 'kasiː')
        self.assertNotEqual(ipa_key('/ma˥/'), ipa_key('/ma˩/'))
        self.assertNotEqual(ipa_key('/ma/'), ipa_key('/mã/'))
        self.assertEqual(ipa_key('/ab,cd/'), '')

    def test_one_edit(self):
        for a,b in [('kasa','kaza'),('kasa','kasas'),('kassa','kasa')]:
            self.assertTrue(one_edit(a,b)); self.assertTrue(one_edit(b,a))
        for a,b in [('kasa','kasa'),('kasa','gaza'),('kasa','ka')]:
            self.assertFalse(one_edit(a,b))

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as root:
            source,dbpath = Path(root)/'source.gz',Path(root)/'targets.sqlite3'
            def row(word,lang,gloss,ipa,**extra):
                return dict(word=word,lang_code=lang,lang=lang,pos='noun',senses=[dict(glosses=[gloss])],sounds=[dict(ipa=ipa)],**extra)
            rows = [row('gift','en','a present','/ɡɪft/'),row('Gift','de','poison','/ɡɪft/'),
                    row('gift','sv','married','/jɪft/'),row('gifts','en','plural','/ɡɪfts/'),
                    row('casinò','it','gambling house','/kaziˈnɔ/'),row('casino','en','gambling house','/kəˈsiːnəʊ/'),
                    row('gift','en','a talent','/ɡɪft/'),row('Gifte','de','plural','/ɡɪftə/')]
            rows[3]['senses'][0]['form_of']=[{'word':'gift'}]
            rows[7]['senses'][0]['tags']=['form-of']
            with gzip.open(source,'wt') as f:
                for r in rows: f.write(json.dumps(r)+'\n')
            ingest(source,dbpath)
            with self.assertRaises(ValueError): ingest(source,dbpath)
            mine(dbpath)
            with self.assertRaises(ValueError): mine(dbpath)
            db=sqlite3.connect(dbpath)
            self.assertEqual(db.execute('SELECT count(*) FROM lexemes').fetchone()[0],5)
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0],6)
            pairs=db.execute('SELECT a.lang,b.lang,c.channels FROM candidates c JOIN lexemes a ON a.id=c.a JOIN lexemes b ON b.id=c.b').fetchall()
            self.assertFalse(any(a==b for a,b,_ in pairs))
            self.assertTrue(any({a,b}=={'en','de'} and mask&1 and mask&4 for a,b,mask in pairs))
            self.assertTrue(any({a,b}=={'de','sv'} and mask&8 for a,b,mask in pairs))
            self.assertTrue(any({a,b}=={'it','en'} and mask==2 for a,b,mask in pairs))
            en=json.loads(db.execute("SELECT body FROM lexemes WHERE lang='en' AND word='gift'").fetchone()[0])
            self.assertEqual(len(en['entries']),2)
            self.assertEqual(len(en['entries'][0]['raw_sha256']),64)
            self.assertIn('source_url',en)
            db.close()
            finalize(dbpath)
            result=query(dbpath,language='en',other_language='de',word='GIFT')
            self.assertEqual(len(result['items']),1)
            self.assertEqual(result['items'][0]['truth'],'unreviewed-lead')
            self.assertEqual(result['items'][0]['semantic_signal'],'low-gloss-overlap')
            self.assertEqual(result['items'][0]['match_evidence']['shared_ipa_keys'],['ɡɪft'])
            self.assertTrue((Path(root)/'targets.csv.gz').is_file())
            self.assertEqual(query(dbpath,language='en',other_language='it')['items'][0]['semantic_signal'],'shared-gloss-evidence')
            first=query(dbpath,limit=1);second=query(dbpath,offset=1,limit=1)
            self.assertTrue(first['has_more'])
            self.assertNotEqual(first['items'][0]['id'],second['items'][0]['id'])
            self.assertFalse(query(dbpath,word='nonexistent')['items'])
            for options in ({'limit':101},{'offset':-1},{'channel':'fake'},{'language':"';drop table queue"},{'language':'en','other_language':'en'}):
                with self.assertRaises(ValueError): query(dbpath,**options)
            self.assertEqual(query(Path(root)/'missing.sqlite3')['status'],'unavailable')

    def test_csv_formula_safety(self):
        self.assertEqual(spreadsheet_safe('=HYPERLINK("bad")'), '\'=HYPERLINK("bad")')
        self.assertEqual(spreadsheet_safe('ordinary'),'ordinary')


if __name__ == '__main__': unittest.main()
