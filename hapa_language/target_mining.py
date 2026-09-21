"""Broad, offline Wiktextract lead mining; never creates or approves Cards.

Run with ``python -m hapa_language.target_mining --help``. No subprocesses,
threads, network requests, learner-store access or publication side effects.
"""
import argparse
import csv
import gzip
import hashlib
import itertools
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

VERSION = "hapa.language.target-miner.v1"
SOURCE_URL = "https://kaikki.org/dictionary/raw-wiktextract-data.jsonl.gz"
LICENSE = "CC-BY-SA-4.0"
CHANNELS = {1: "spelling", 2: "accent-folded-spelling", 4: "IPA-match", 8: "IPA-one-edit"}
POS = {"noun", "verb", "adj", "adv", "phrase", "intj", "pron", "prep", "postp", "conj", "det", "particle", "num", "article"}
STOP = set("a an the to of in on at and or as for from with by that this is it be one someone something especially usually used having relating any which who its his her their person thing very also not".split())


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def progress(stage, **values):
    print(packed({"stage": stage, **values}), flush=True)


def form_key(word):
    return unicodedata.normalize("NFC", word).casefold()


def folded_key(word):
    return "".join(c for c in unicodedata.normalize("NFD", form_key(word)) if not unicodedata.combining(c))


def ipa_key(ipa):
    # Keep tone, length, nasalization and other contrastive marks. This is a
    # transcription heuristic, not a claim of acoustic or phonemic equivalence.
    value = unicodedata.normalize("NFC", ipa.strip().strip("/[]"))
    value = value.translate(str.maketrans("", "", "ˈˌ."))
    if any(c.isspace() for c in value) or any(c in value for c in "(),/[]~"):
        return ""
    return value if 2 <= len(value) <= 32 else ""


def one_edit(a, b):
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), len(a))
    return a[i:] == b[i + 1:]


def connect(path, readonly=False):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) if readonly else sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    if not readonly:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA cache_size=-131072")
    return db


def ingest(source, output, dump_date=None, extraction_date=None):
    if output.exists():
        raise ValueError("Refusing to overwrite an existing discovery database")
    output.parent.mkdir(parents=True, exist_ok=True)
    db = connect(output)
    db.executescript("""
      CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE entries (line INTEGER PRIMARY KEY, lang TEXT, word TEXT, body TEXT);
      CREATE TABLE lexemes (id INTEGER PRIMARY KEY, lang TEXT, language TEXT, word TEXT,
        form TEXT, folded TEXT, body TEXT, UNIQUE(lang,word));
      CREATE TABLE sounds (lexeme INTEGER, key TEXT, PRIMARY KEY(lexeme,key));
      CREATE TABLE candidates (a INTEGER,b INTEGER,channels INTEGER,similarity REAL,
        PRIMARY KEY(a,b)) WITHOUT ROWID;
    """)
    meta = {"schema": VERSION, "status": "importing", "source_url": SOURCE_URL,
            "license": LICENSE, "attribution": "Wiktionary contributors; extracted by Tatu Ylonen / Kaikki.org / Wiktextract",
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "source_page": "https://kaikki.org/dictionary/rawdata.html",
            "dump_date": dump_date, "extraction_date": extraction_date,
            "limitations": "English-edition coverage and English-gloss triage bias; no reviewed semantic/acoustic claims; no raw recordings acquired"}
    db.executemany("INSERT INTO metadata VALUES (?,?)", [(k, packed(v)) for k,v in meta.items()])
    h = hashlib.sha256()
    with source.open("rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    db.execute("INSERT INTO metadata VALUES ('source_sha256',?)", (packed(h.hexdigest()),))
    counts = Counter()
    with gzip.open(source, "rb") as f:
        for line, raw in enumerate(f, 1):
            counts["source_rows"] += 1
            item = json.loads(raw)
            word, lang = item.get("word", ""), item.get("lang_code", "")
            if item.get("pos") not in POS or not lang or lang == "mul" or not 2 <= len(word) <= 64:
                counts["excluded_entry"] += 1
                continue
            senses = []
            for index, sense in enumerate(item.get("senses", [])):
                if not sense.get("glosses") or sense.get("form_of") or sense.get("alt_of") or "form-of" in sense.get("tags", []):
                    continue
                senses.append({"index": index, "glosses": sense["glosses"],
                               "tags": sense.get("tags", []), "topics": sense.get("topics", [])})
            if not senses:
                counts["no_lexical_sense"] += 1
                continue
            body = {"line": line, "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "language": item.get("lang", lang), "pos": item["pos"], "senses": senses,
                    "sounds": [{k: s[k] for k in ("ipa", "tags", "note", "text", "audio", "ogg_url", "mp3_url") if k in s}
                               for s in item.get("sounds", []) if s.get("ipa") or s.get("audio")]}
            db.execute("INSERT INTO entries VALUES (?,?,?,?)", (line,lang,word,packed(body)))
            counts["retained_entries"] += 1
            if counts["retained_entries"] % 50000 == 0:
                db.commit()
                progress("ingest", **counts)
    db.commit()
    progress("indexing_lexemes", **counts)
    db.execute("CREATE INDEX entries_word ON entries(lang,word)")
    rows = db.execute("SELECT lang,word,body FROM entries ORDER BY lang,word,line")
    for (lang,word), group in itertools.groupby(rows, key=lambda r:(r["lang"],r["word"])):
        entries = [json.loads(r["body"]) for r in group]
        body = {"lang": lang, "language": entries[0]["language"], "word": word,
                "id": "hl-target-lexeme:" + hashlib.sha256(packed([lang,word]).encode()).hexdigest()[:24],
                "source_url": "https://en.wiktionary.org/wiki/" + quote(word, safe="") + "#" + quote(entries[0]["language"].replace(" ", "_")),
                "entries": entries}
        cur = db.execute("INSERT INTO lexemes(lang,language,word,form,folded,body) VALUES (?,?,?,?,?,?)",
                         (lang,body["language"],word,form_key(word),folded_key(word),packed(body)))
        keys = {ipa_key(s["ipa"]) for e in entries for s in e["sounds"] if s.get("ipa")}
        db.executemany("INSERT INTO sounds VALUES (?,?)", [(cur.lastrowid,k) for k in sorted(keys) if k])
        counts["lexemes"] += 1
        if counts["lexemes"] % 50000 == 0:
            db.commit()
            progress("lexemes", lexemes=counts["lexemes"])
    db.executescript("CREATE INDEX lexeme_form ON lexemes(form); CREATE INDEX lexeme_folded ON lexemes(folded); CREATE INDEX sound_key ON sounds(key);")
    db.execute("UPDATE metadata SET value=? WHERE key='status'", (packed("imported"),))
    db.execute("INSERT INTO metadata VALUES ('import_counts',?)", (packed(dict(counts)),))
    db.commit()
    db.close()
    progress("import_complete", **counts)


def mine(path):
    db = connect(path)
    status = json.loads(db.execute("SELECT value FROM metadata WHERE key='status'").fetchone()[0])
    if status != "imported":
        raise ValueError("Mining requires an imported, not previously mined database")
    db.execute("UPDATE metadata SET value=? WHERE key='status'", (packed("mining"),))
    db.commit()
    langs = dict(db.execute("SELECT id,lang FROM lexemes"))
    counts = Counter()

    def add(a,b,channel,similarity=1):
        if a == b or langs[a] == langs[b]:
            return
        a,b = sorted((a,b))
        db.execute("INSERT INTO candidates VALUES (?,?,?,?) ON CONFLICT(a,b) DO UPDATE SET channels=channels|excluded.channels,similarity=MAX(similarity,excluded.similarity)", (a,b,channel,similarity))
        counts["match_observations"] += 1
        if counts["match_observations"] % 100000 == 0:
            db.commit()
            progress("mining", **counts)

    for field, channel in (("form",1),("folded",2)):
        rows = db.execute(f"SELECT id,{field} AS key FROM lexemes ORDER BY {field},id")
        for key, group in itertools.groupby(rows, key=lambda r:r["key"]):
            ids = [r["id"] for r in group]
            # All exact/folded spelling groups, no top-N language filter.
            for a,b in itertools.combinations(ids,2):
                add(a,b,channel)
        db.commit()
        progress("spelling_complete", channel=field, **counts)
    sound_map = {}
    for key, group in itertools.groupby(db.execute("SELECT key,lexeme FROM sounds ORDER BY key,lexeme"), key=lambda r:r["key"]):
        ids = [r["lexeme"] for r in group]
        sound_map[key] = ids
        for a,b in itertools.combinations(ids,2):
            add(a,b,4)
    db.commit()
    progress("exact_ipa_complete", pronunciation_keys=len(sound_map), **counts)
    # Deletion signatures find one insertion/deletion/substitution without a
    # quadratic whole-corpus comparison. Long/very-short forms are out of scope.
    db.execute("CREATE TABLE signatures (key TEXT, original TEXT)")
    for key in sorted(sound_map):
        if 4 <= len(key) <= 12:
            db.executemany("INSERT INTO signatures VALUES (?,?)", [(d,key) for d in sorted({key[:i]+key[i+1:] for i in range(len(key))})])
    db.commit()
    db.execute("CREATE INDEX signature_key ON signatures(key)")
    rows = db.execute("SELECT key,original FROM signatures ORDER BY key,original")
    for signature, group in itertools.groupby(rows, key=lambda r:r["key"]):
        originals = [r["original"] for r in group]
        if signature in sound_map and len(signature) >= 4:
            originals.append(signature)
        if len(originals) > 128:
            counts["oversized_near_signature_groups_skipped"] += 1
            continue
        for left,right in itertools.combinations(originals,2):
            if not one_edit(left,right):
                continue
            # Repeated-character deletion signatures can discover a pair twice;
            # the candidate primary key removes that duplication.
            for a in sound_map[left]:
                for b in sound_map[right]:
                    add(a,b,8,round(1 - 1 / max(len(left),len(right)), 4))
    db.commit()
    counts["unique_pairs"] = db.execute("SELECT count(*) FROM candidates").fetchone()[0]
    db.execute("INSERT INTO metadata VALUES ('mining_counts',?)", (packed(dict(counts)),))
    db.execute("UPDATE metadata SET value=? WHERE key='status'", (packed("mined"),))
    db.commit()
    db.close()
    progress("mining_complete", **counts)


def glosses(lexeme):
    return [g for e in lexeme["entries"] for s in e["senses"] for g in s["glosses"]]


def tokens(text):
    return set(re.findall(r"[a-z]{3,}",text.casefold())) - STOP


def semantic_signal(left,right):
    ls,rs = glosses(left),glosses(right)
    lnorm = {re.sub(r"[^a-z0-9 ]", "",g.lower()).strip() for g in ls}
    rnorm = {re.sub(r"[^a-z0-9 ]", "",g.lower()).strip() for g in rs}
    shared = bool((lnorm & rnorm) - {""})
    ltok,rtok = tokens(" ".join(ls)),tokens(" ".join(rs))
    overlap = len(ltok & rtok) / max(1,min(len(ltok),len(rtok)))
    if shared:
        return "shared-gloss-evidence",round(overlap,3)
    return ("low-gloss-overlap" if overlap < .2 else "meaning-overlap-unresolved"),round(overlap,3)


def target(db,row):
    left = json.loads(db.execute("SELECT body FROM lexemes WHERE id=?",(row["a"],)).fetchone()[0])
    right = json.loads(db.execute("SELECT body FROM lexemes WHERE id=?",(row["b"],)).fetchone()[0])
    signal,overlap = semantic_signal(left,right)
    ident = "hl-target:" + hashlib.sha256(packed(sorted([left["id"],right["id"]])).encode()).hexdigest()[:24]
    lkeys={ipa_key(s['ipa']) for e in left['entries'] for s in e['sounds'] if s.get('ipa')} - {''}
    rkeys={ipa_key(s['ipa']) for e in right['entries'] for s in e['sounds'] if s.get('ipa')} - {''}
    evidence={'spelling_key':form_key(left['word']) if row['channels']&1 else None,
              'accent_folded_key':folded_key(left['word']) if row['channels']&2 else None,
              'shared_ipa_keys':sorted(lkeys&rkeys),
              'one_edit_ipa_examples':[[a,b] for a in sorted(lkeys) for b in sorted(rkeys) if 4<=len(a)<=12 and 4<=len(b)<=12 and one_edit(a,b)][:20] if row['channels']&8 else []}
    return {"id": ident, "truth": "unreviewed-lead", "channels": [v for k,v in CHANNELS.items() if row["channels"] & k],
            "semantic_signal": signal,"gloss_token_overlap":overlap,
            "left":left,"right":right,"match_evidence":evidence,"license":LICENSE}


def lexeme_features(lexeme):
    gs = glosses(lexeme)
    normal = {re.sub(r"[^a-z0-9 ]", "",g.lower()).strip() for g in gs} - {""}
    ts = tokens(" ".join(gs))
    tags = {t for e in lexeme["entries"] for s in e["senses"] for t in s["tags"]}
    historic = bool(re.search(r"^(Old|Middle|Ancient|Proto-|Classical)\b",lexeme["language"])) or "-pro" in lexeme["lang"]
    marked = bool(tags & {"archaic", "obsolete", "rare", "dated", "historical"})
    return normal,ts,historic,marked


def finalize(path):
    """Build an indexed review queue and compact, spreadsheet-safe export."""
    db=connect(path)
    status=json.loads(db.execute("SELECT value FROM metadata WHERE key='status'").fetchone()[0])
    if status != "mined": raise ValueError("Finalization requires a mined database")
    db.executescript("""CREATE TABLE queue (a INTEGER,b INTEGER,channels INTEGER,similarity REAL,
        semantic TEXT,priority INTEGER,overlap REAL,lang_a TEXT,lang_b TEXT,word_a TEXT,word_b TEXT,
        PRIMARY KEY(a,b)) WITHOUT ROWID;""")
    @lru_cache(maxsize=8192)
    def get(n):
        l=json.loads(db.execute("SELECT body FROM lexemes WHERE id=?",(n,)).fetchone()[0])
        return l,lexeme_features(l)
    signals=Counter(); channels=Counter(); pairs=Counter(); observed_languages=set()
    start=time.monotonic()
    for n,row in enumerate(db.execute("SELECT * FROM candidates ORDER BY a,b"),1):
        left,lf=get(row["a"]); right,rf=get(row["b"])
        shared=bool(lf[0]&rf[0]); overlap=len(lf[1]&rf[1])/max(1,min(len(lf[1]),len(rf[1])))
        signal="shared-gloss-evidence" if shared else "low-gloss-overlap" if overlap<.2 else "meaning-overlap-unresolved"
        # An editorial queue score, never a semantic confidence or frequency.
        priority=(45 if signal=="low-gloss-overlap" else 20 if signal=="meaning-overlap-unresolved" else 0)
        mask=row["channels"]
        priority += 25 if mask&1 else 18 if mask&2 else 0
        priority += 25 if mask&4 else 15 if mask&8 else 0
        priority -= 15 if lf[2] or rf[2] else 0
        priority -= 10 if lf[3] or rf[3] else 0
        priority -= 10 if min(len(left["word"]),len(right["word"]))<3 else 0
        priority=max(0,priority)
        db.execute("INSERT INTO queue VALUES (?,?,?,?,?,?,?,?,?,?,?)",(row["a"],row["b"],mask,row["similarity"],signal,priority,round(overlap,3),left["lang"],right["lang"],left["word"],right["word"]))
        signals[signal]+=1; pairs[(left["lang"],right["lang"])]+=1
        observed_languages.update((left["lang"],right["lang"]))
        for bit,name in CHANNELS.items():
            if mask&bit: channels[name]+=1
        if n%100000==0:
            db.commit(); progress("triage", pairs=n,elapsed_seconds=round(time.monotonic()-start))
    db.executescript("""CREATE INDEX queue_rank ON queue(priority DESC,a,b);
      CREATE INDEX queue_lang_a ON queue(lang_a,priority DESC,a,b);
      CREATE INDEX queue_lang_b ON queue(lang_b,priority DESC,a,b);
      CREATE INDEX queue_semantic ON queue(semantic,priority DESC,a,b);
      CREATE INDEX queue_word_a ON queue(word_a); CREATE INDEX queue_word_b ON queue(word_b);""")
    coverage=[dict(r) for r in db.execute("SELECT l.lang,l.language,count(*) lexemes,sum(EXISTS(SELECT 1 FROM sounds s WHERE s.lexeme=l.id)) with_ipa FROM lexemes l GROUP BY l.lang ORDER BY lexemes DESC,l.lang")]
    summary={"schema":VERSION,"status":"ready","unique_pairs":sum(signals.values()),"candidate_languages":len(observed_languages),
             "language_pairs":len(pairs),"channels_overlapping":dict(channels),"semantic_signals":dict(signals),
             "lexemes":sum(c["lexemes"] for c in coverage),"indexed_languages":len(coverage),"coverage":coverage,
             "top_language_pairs":[{"languages":list(k),"count":v} for k,v in pairs.most_common(40)],
             "near_ipa_scope":"one Unicode-codepoint edit; 4–12 codepoints; stress/syllable marks omitted; tone/length/diacritics retained; signature groups >128 skipped",
             "truth":"All rows are unreviewed leads, NOT confirmed false friends, acoustic measurements, Cards, or accepted lessons.",
             "semantic_warning":"Low English-gloss token overlap does not prove different meanings; shared gloss evidence may still hide a partial false friend.",
             "source":{r["key"]:json.loads(r["value"]) for r in db.execute("SELECT * FROM metadata")}}
    db.execute("INSERT INTO metadata VALUES ('summary',?)",(packed(summary),))
    db.execute("UPDATE metadata SET value=? WHERE key='status'",(packed("ready"),))
    db.commit()
    (path.parent/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    with (path.parent/'coverage.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['lang','language','lexemes','with_ipa']);writer.writeheader();writer.writerows(coverage)
    with gzip.open(path.parent/'targets.csv.gz','wt',newline='',encoding='utf-8') as f:
        writer=csv.writer(f)
        writer.writerow(['target_id','priority_not_confidence','channels','semantic_signal','lang_a','word_a','glosses_a_preview','ipa_a','source_a','lang_b','word_b','glosses_b_preview','ipa_b','source_b','source_sha256','license','truth'])
        for row in db.execute('SELECT * FROM queue ORDER BY priority DESC,a,b'):
            left,_=get(row['a']);right,_=get(row['b'])
            ident="hl-target:"+hashlib.sha256(packed(sorted([left['id'],right['id']])).encode()).hexdigest()[:24]
            fields=[ident,row['priority'],'; '.join(v for k,v in CHANNELS.items() if row['channels']&k),row['semantic']]
            for l in (left,right):
                ipas=sorted({s['ipa'] for e in l['entries'] for s in e['sounds'] if s.get('ipa')})
                fields.extend([l['lang'],l['word'],' | '.join(glosses(l))[:700],' | '.join(ipas),l['source_url']])
            fields.extend([summary['source']['source_sha256'],LICENSE,'unreviewed-lead'])
            writer.writerow([spreadsheet_safe(v) for v in fields])
    db.close()
    progress('ready',unique_pairs=summary['unique_pairs'],candidate_languages=len(observed_languages),language_pairs=len(pairs))


def spreadsheet_safe(value):
    text=str(value)
    return "'"+text if text.lstrip().startswith(('=','+','-','@','\t','\r','\n')) else text


def query(path, language='', other_language='', channel='', semantic='', word='', offset=0, limit=30):
    if language and language == other_language:
        raise ValueError('Choose two different language labels')
    if limit<1 or limit>100 or offset<0 or offset>10000000 or len(word)>64:
        raise ValueError('Invalid discovery query bounds')
    if channel and channel not in CHANNELS.values(): raise ValueError('Unknown discovery channel')
    if semantic and semantic not in {'low-gloss-overlap','shared-gloss-evidence','meaning-overlap-unresolved'}: raise ValueError('Unknown semantic signal')
    if not path.is_file():
        return {'ok':True,'status':'unavailable','items':[], 'message':'No broad discovery dataset is installed in this state root.'}
    db=connect(path,readonly=True)
    try:
        status=json.loads(db.execute("SELECT value FROM metadata WHERE key='status'").fetchone()[0])
        if status!='ready': return {'ok':True,'status':status,'items':[],'message':'Discovery index is still being built.'}
        summary=json.loads(db.execute("SELECT value FROM metadata WHERE key='summary'").fetchone()[0])
        clauses=[];params=[]
        for lang in (language,other_language):
            if lang:
                if not re.fullmatch(r'[a-zA-Z0-9-]{1,32}',lang): raise ValueError('Invalid language code')
                clauses.append('(lang_a=? OR lang_b=?)');params.extend([lang,lang])
        if channel:
            clauses.append('channels & ? != 0');params.append(next(k for k,v in CHANNELS.items() if v==channel))
        if semantic: clauses.append('semantic=?');params.append(semantic)
        if word:
            ids=[r[0] for r in db.execute('SELECT id FROM lexemes WHERE form=?',(form_key(word),))]
            if not ids: return {'ok':True,'status':'ready','items':[],'summary':summary,'offset':offset,'has_more':False}
            placeholders=','.join('?' for _ in ids)
            clauses.append(f'(a IN ({placeholders}) OR b IN ({placeholders}))');params.extend(ids+ids)
        where=' WHERE '+' AND '.join(clauses) if clauses else ''
        # Prevent an adversarial expensive filter from monopolizing the server.
        deadline=time.monotonic()+15
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        rows=list(db.execute('SELECT * FROM queue'+where+' ORDER BY priority DESC,a,b LIMIT ? OFFSET ?',params+[limit+1,offset]))
        items=[]
        for row in rows[:limit]:
            result=target(db,row);result['priority']=row['priority'];items.append(result)
        return {'ok':True,'status':'ready','items':items,'summary':summary,'offset':offset,'has_more':len(rows)>limit}
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command",required=True)
    imp = sub.add_parser("ingest"); imp.add_argument("source",type=Path); imp.add_argument("database",type=Path)
    imp.add_argument('--dump-date'); imp.add_argument('--extraction-date')
    m = sub.add_parser("mine"); m.add_argument("database",type=Path)
    f = sub.add_parser("finalize"); f.add_argument("database",type=Path)
    q = sub.add_parser("query"); q.add_argument("database",type=Path)
    for name in ('language','other-language','channel','semantic','word'): q.add_argument('--'+name,default='')
    q.add_argument('--offset',type=int,default=0);q.add_argument('--limit',type=int,default=30)
    args = parser.parse_args()
    if args.command == "ingest": ingest(args.source,args.database,args.dump_date,args.extraction_date)
    elif args.command == "mine": mine(args.database)
    elif args.command == "finalize": finalize(args.database)
    elif args.command == "query": print(packed(query(args.database,args.language,args.other_language,args.channel,args.semantic,args.word,args.offset,args.limit)))


if __name__ == "__main__":
    main()
