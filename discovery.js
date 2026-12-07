"use strict";
(() => {
  const $=id=>document.getElementById(id);
  const el=(tag,value,cls)=>{const e=document.createElement(tag);e.textContent=value;if(cls)e.className=cls;return e;};
  let offset=0,last=null,ready=false,busy=false;
  const fields=['language','other_language','channel','semantic','word'];
  function render(item) {
    const section=el('article','','target');
    section.append(el('h2',`${item.left.word} ↔ ${item.right.word}`),el('p',`${item.channels.join(' · ')} / queue priority ${item.priority}`,'meta'));
    const pair=el('div','','pair');
    for(const lex of [item.left,item.right]) {
      const side=el('section','');side.append(el('h3',`${lex.language} · ${lex.lang}`));
      const ipas=[...new Set(lex.entries.flatMap(e=>e.sounds.filter(s=>s.ipa).map(s=>`${s.ipa}${s.tags?.length?' ('+s.tags.join(', ')+')':''}`)))];
      side.append(el('p',ipas.length?ipas.slice(0,6).join(' / '):'No usable IPA in this source entry','ipa'));
      const senses=lex.entries.flatMap(e=>e.senses.map(s=>`${s.glosses.join(' / ')}${s.tags?.length?' ['+s.tags.join(', ')+']':''}`));
      const list=el('ol','');senses.slice(0,3).forEach(s=>list.append(el('li',s)));side.append(list);
      if(senses.length>3) side.append(el('p',`${senses.length-3} additional senses in evidence`,'meta'));
      const a=el('a','Wiktionary source & contributors');const url=new URL(lex.source_url);
      if(url.origin==='https://en.wiktionary.org'){a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';side.append(a);}
      pair.append(side);
    }
    section.append(pair,el('p',`${item.semantic_signal} · Not yet reviewed`,'meta'));
    const details=el('details','');details.append(el('summary','All senses, original IPA & exact source references'),el('pre',JSON.stringify(item,null,2)));section.append(details);
    return section;
  }
  async function fetchPage(params,retry=true) {
    const response=await fetch('/v1/discovery-targets?'+params,{credentials:'same-origin',cache:'no-store'});
    if(response.status===401 && retry) {
      const error=await response.json();
      if(error.stage==='auth'){await bootstrap();return fetchPage(params,false);}
    }
    if(!response.ok) throw new Error(`query_${response.status}`);
    return response.json();
  }
  async function bootstrap(){const r=await fetch('/session/bootstrap',{method:'POST',credentials:'same-origin',headers:{'X-Hapa-Bootstrap':'first-party-ui-v1'}});if(!r.ok)throw new Error(`session_${r.status}`);}
  async function load() {
    if(busy)return;busy=true;['search','prev','next','download'].forEach(k=>$(k).disabled=true);
    $('status').textContent='Searching the local target index…';$('results').replaceChildren();
    try {
      if(!ready){await bootstrap();ready=true;}
      const params=new URLSearchParams({offset:String(offset),limit:'30'});fields.forEach(k=>params.set(k,$(k).value.trim()));
      const result=await fetchPage(params);last=result;
      if(result.status!=='ready'){ $('overview').textContent=`Discovery dataset: ${result.status}`;$('status').textContent=result.message||`Dataset ${result.status}. Reload when the build finishes.`;return; }
      const s=result.summary;
      $('overview').textContent=`${s.unique_pairs.toLocaleString()} unique pairs · ${s.candidate_languages.toLocaleString()} language labels · ${s.language_pairs.toLocaleString()} language pairs`;
      for(const key of ['language','other_language']) if($(key).options.length===1) {
        const selected=$(key).value;
        [...s.coverage].sort((a,b)=>a.language.localeCompare(b.language)).forEach(l=>{const o=el('option',`${l.language} (${l.lang})`);o.value=l.lang;$(key).append(o);});$(key).value=selected;
      }
      $('results').replaceChildren(...result.items.map(render));
      $('status').textContent=result.items.length?`Showing results ${offset+1}–${offset+result.items.length}. Priority is a sorting heuristic, not linguistic confidence.`:'No results match these filters. Try clearing the word or meaning filter.';
      $('provenance').textContent=JSON.stringify(s,null,2);
      $('prev').disabled=offset===0;$('next').disabled=!result.has_more;$('download').disabled=!result.items.length;
    } catch(error) {last=null;$('status').textContent=`Could not load (${error.message}). Try Find targets again with a narrower filter.`;}
    finally {busy=false;$('search').disabled=false;}
  }
  $('filters').addEventListener('submit',e=>{e.preventDefault();offset=0;load();});
  $('prev').addEventListener('click',()=>{offset=Math.max(0,offset-30);load();});
  $('next').addEventListener('click',()=>{offset+=30;load();});
  $('download').addEventListener('click',()=>{if(!last)return;const url=URL.createObjectURL(new Blob([JSON.stringify(last,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='hapa-language-targets-page.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
  load();
})();
