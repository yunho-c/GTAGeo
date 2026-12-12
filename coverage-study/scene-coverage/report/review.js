const paths={
  search:'M20 20l-5-5 M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  check:'m4 12 5 5L20 6',left:'M15 6l-6 6 6 6',right:'m9 6 6 6-6 6',
  external:'M10 5H4v15h15v-6M13 4h7v7M20 4 10 14',
  edit:'M15 5l4 4M4 20l5-1L21 7l-4-4L5 15z',plus:'M12 5v14M5 12h14',minus:'M5 12h14',
  sliders:'M3 7h6m4 0h8M3 17h11m4 0h3M13 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  help:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M9 9a3 3 0 1 1 5 2l-2 1.5V14m0 3v.1',
  plot:'M3 3v18h18M7 15h.5m3-6h.5m5 3h.5M19 5h.5M13 16h.5',
  cube:'M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5m-9 5v10',
  fit:'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  expand:'M9 4H4v5m11-5h5v5m0 6v5h-5m-6 0H4v-5',close:'M5 5l14 14M5 19 19 5'
};
function icon(name){
  return '<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="'+(name==='plot'?2.65:1.8)+'" stroke-linejoin="round" stroke-linecap="round"><path d="'+paths[name]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon));
document.querySelectorAll('[data-close]').forEach(btn=>{
  if(!btn.textContent)btn.innerHTML=icon('close');
  btn.onclick=()=>btn.closest('dialog').close();
});
document.querySelectorAll('dialog').forEach(d=>d.addEventListener('click',e=>{
  const r=d.getBoundingClientRect();
  if(e.target===d && (e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))d.close();
}));
const study=JSON.parse($('data').textContent),scenes=study.scenes,examples=Object.keys(poses);
const labels=['Well matched','Over only','Under only','Both'];
const storageKey='gtageo-review-'+study.publication.release;
const viewer=createView();
const esc=value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const count=n=>n.toLocaleString('en-US');
const pct=(n,places=1)=>(n*100).toFixed(places)+'%';
const readScore=(n,cut)=>n<cut/100 && +(n*100).toFixed(1)===cut?'&lt;'+cut+'%':pct(n);
const title=s=>s.name||'Unnamed road';
const dot='<i class="dot"></i>';
let ref='crop',tab=-1,selected=examples[0],over=10,under=10,group=[],filtered=[],current=null,log={},stored=true,timer;
try{
  log=JSON.parse(localStorage.getItem(storageKey)||'{}')||{};
  localStorage.setItem(storageKey+'-check','1');
  localStorage.removeItem(storageKey+'-check');
}catch{stored=false}
window.addEventListener('storage',e=>{
  if(e.key===storageKey){log=JSON.parse(e.newValue||'{}');render()}
});
function toast(msg){
  $('toast').textContent=msg;$('toast').hidden=false;
  clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,2400);
}
function inScope(s){
  switch($('scope').value){
    case 'all':return true;
    case 'historical':return !s.eligible;
    case 'examples':return examples.includes(s.scene);
    case 'current':return s.eligible;
    default:return s.eligible && s.split===$('scope').value;
  }
}
function category(m){return +(m.extra>=over/100)+2*(m.gap>=under/100)}
function proximity(m){return Math.min(Math.abs(m.extra*100-over),Math.abs(m.gap*100-under))}
function record(s,r=ref){return log[r+'/'+s.scene]||{}}
function accepts(s){
  const r=record(s);
  switch($('statusFilter').value){
    case 'pending':return !r.label;
    case 'done':return !!r.label;
    case 'check':return r.label==='Unsure';
    case 'changed':return r.label && r.label!=='Unsure' && r.label!==r.proposed;
    case 'near':return proximity(s[ref])<=1+1e-10;
    default:return true;
  }
}
function sortOrder(a,b){
  const index=s=>examples.includes(s.scene)?examples.indexOf(s.scene):5;
  switch($('sort').value){
    case 'over':return b[ref].extra-a[ref].extra;
    case 'under':return b[ref].gap-a[ref].gap;
    case 'close':return proximity(a[ref])-proximity(b[ref]);
    case 'name':return title(a).localeCompare(title(b));
    case 'stations':return b.stations-a.stations;
    case 'examples':return index(a)-index(b);
    default:return a.scene.localeCompare(b.scene);
  }
}
const tabOrder=[-1,1,2,3,0];
for(const n of tabOrder){
  const btn=document.createElement('button');
  btn.className='c'+n;
  btn.innerHTML=(n===-1?'All':dot+labels[n])+'<em></em>';
  btn.onclick=()=>{tab=n;render()};
  $('tabs').append(btn);
}
function scores(m){
  function bar(label,n,limit,index,text){
    return '<div class="metric c'+index+'" style="--shade:'+(index===1?'#ed813f':'#409be7')+';--pc:'+pct(n,5)+';--cut:'+limit+'%">'+
      '<div class="metrichead"><span>'+dot+label+'</span><strong title="'+pct(n,4)+' · Cutoff '+limit+'%" class="'+(n>=limit/100?'on':'')+'">'+readScore(n,limit)+'</strong></div>'+
      '<div class="track" title="Cutoff at '+limit+'%"></div><p>'+text+'</p></div>';
  }
  const t=current;
  $('scores').innerHTML=bar('Over · Extra coverage',m.extra,over,1,count(m.extra_voxels)+' of '+count(m.near_voxels)+' nearby cells lie more than 5 m outside the footprint.')+
    bar('Under · Surface gap',m.gap,under,2,count(m.gap_samples)+' of '+count(m.sample_n)+' solid samples lie more than 10 m from a confirmed surface.')+
    '<div id="stats"><span title="Solid area of this reference divided by the original solid area">Area retained <b>'+pct(m.area_m2/t.original.area_m2)+'</b></span>'+
    '<span title="Depth-confirmed solid area divided by reference area">Direct coverage <b>'+pct(m.direct)+'</b></span>'+
    '<span title="Share of solid samples confirmed by at least two stations">2+ views <b>'+pct(m.two_views)+'</b></span>'+
    '<span title="Number of stations over 5 m outside the footprint">Cameras outside <b>'+m.outside_cameras+' / '+t.stations+'</b></span>'+
    '<button id="more">Details '+icon('right')+'</button></div>';
  $('more').onclick=details;
}
function describe(){
  const s=current,m=s[ref],c=category(m),r=record(s);
  $('name').textContent=title(s);
  $('sceneId').textContent=s.scene;
  $('category').innerHTML=dot+labels[c];$('category').className='c'+c;
  $('split').textContent=(s.eligible?'':'Historical · ')+(s.split==='test'?'Test':'Train');
  $('stationCount').textContent=s.stations+(s.stations===1?' camera':' cameras');
  $('inspect').href=inspector(s.scene,ref);
  $('inspect').title='Open '+(ref==='crop'?'captured-depth convex hull':'original mesh')+' on G14W'+(geometry[s.scene].captured?'':' · MapAnything menu only');
  $('prev').disabled=s===filtered[0];$('next').disabled=s===filtered[filtered.length-1];
  scores(m);
  const confirmed=r.label===labels[c] && r.over===over && r.under===under;
  $('reviewLabel').textContent=r.label?'Your review · '+r.label:'Review classification';
  $('saveState').textContent=(!stored?'Session only · Export CSV to keep reviews':r.over && (r.over!==over||r.under!==under)?'Saved at '+r.over+'% over / '+r.under+'% under':r.note||(
    r.label?'Saved in this browser':proximity(m)<=1?'Within 1 percentage point of a cutoff':'Decisions stay in this browser'));
  $('saveState').title=r.note||$('saveState').textContent;
  $('editLabel').textContent=r.note||r.label?'Edit review':'Relabel or note';
  $('agreeLabel').textContent=confirmed?'Confirmed':r.label?'Use '+labels[c]:'Confirm';
  $('agree').disabled=confirmed;
  $('agree').title='Accept the proposed classification of '+labels[c];
  viewer.load(s.scene,ref);
}
function render(scroll=true){
  const q=$('search').value.trim().toLowerCase().replace(/(\d{8})-(\d{6})/,'$1_$2');
  const scoped=scenes.filter(inScope);
  group=scoped.filter(s=>(title(s)+' '+s.scene).toLowerCase().includes(q) && accepts(s));
  const nums=labels.map((_,i)=>group.filter(s=>category(s[ref])===i).length);
  tabOrder.forEach((n,i)=>{
    const b=$('tabs').children[i];
    b.setAttribute('aria-pressed',tab===n);
    b.querySelector('em').textContent=n===-1?group.length:nums[n];
  });
  for(const r of ['crop','original']) $(r).setAttribute('aria-pressed',ref===r);
  $('sortOver').setAttribute('aria-pressed',$('sort').value==='over');
  $('sortUnder').setAttribute('aria-pressed',$('sort').value==='under');
  $('limitLabel').textContent='Cutoffs '+over+'%'+(under===over?'':' / '+under+'%');
  $('ovalue').textContent=over+'%';$('uvalue').textContent=under+'%';
  $('tally').innerHTML=[1,2,3,0].map(i=>'<span class="c'+i+'">'+dot+labels[i]+'<b>'+nums[i]+'</b></span>').join('');
  $('nearCount').textContent=group.filter(s=>proximity(s[ref])<=1+1e-10).length+' of '+group.length+' scenes within 1 percentage point of either cutoff.';
  filtered=group.filter(s=>tab===-1||category(s[ref])===tab).sort(sortOrder);
  current=filtered.find(s=>s.scene===selected)||filtered[0];
  if(current) selected=current.scene;
  $('empty').hidden=!!current;$('detail').hidden=!current;
  $('resultCount').textContent=filtered.length+(filtered.length===1?' scene':' scenes');
  $('reviewCount').textContent=scoped.filter(s=>record(s).label).length+' / '+scoped.length+' reviewed';
  $('reviewCount').title='Across this scene set for the selected mesh';
  $('plot').disabled=!group.length;
  $('list').innerHTML=filtered.map(s=>{
    const m=s[ref],c=category(m),r=record(s);
    function cell(n,cut,isOver){
      return '<span class="val c'+(isOver?1:2)+(n>=cut/100?' hot':'')+'" style="--shade:'+(isOver?'#ec7832':'#4999e0')+';--pc:'+pct(n,4)+'">'+readScore(n,cut)+'<i></i></span>';
    }
    const tooltip=title(s)+' · '+labels[c]+(r.label?' · Reviewed as '+r.label:'');
    return '<button class="row c'+c+'" data-id="'+s.scene+'" aria-label="'+esc(tooltip)+' · '+s.scene+' · '+pct(m.extra,2)+' over · '+pct(m.gap,2)+' under" title="'+esc(tooltip)+'" aria-current="'+(s===current)+'">'+
      '<span class="street"><b>'+esc(title(s))+'</b><small>'+dot+s.scene+(r.label?'<strong>'+(r.label==='Unsure'?'?':r.label===r.proposed?'✓':'↺')+'</strong>':r.note?'<strong>✎</strong>':'')+'</small></span>'+
      cell(m.extra,over,true)+cell(m.gap,under,false)+'</button>';
  }).join('');
  if(current) describe();
  if(scroll)reveal();
}
function reveal(){
  const list=$('list'),row=list.querySelector('[aria-current="true"]');
  if(!row)return;
  const a=list.getBoundingClientRect(),b=row.getBoundingClientRect();
  if(b.top<a.top)list.scrollTop+=b.top-a.top;
  if(b.bottom>a.bottom)list.scrollTop+=b.bottom-a.bottom;
}
function pick(s){
  if(!s)return;
  if(document.activeElement?.closest('#list'))$('list').querySelector('[data-id="'+s.scene+'"]').focus({preventScroll:true});
  selected=s.scene;current=s;
  for(const row of $('list').children)row.setAttribute('aria-current',row.dataset.id===selected);
  describe();reveal();
}
function step(n){pick(filtered[filtered.indexOf(current)+n])}
$('list').onclick=e=>{const row=e.target.closest('button');if(row)pick(filtered.find(s=>s.scene===row.dataset.id))};
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
document.addEventListener('keydown',e=>{
  if(document.querySelector('dialog[open]')||e.metaKey||e.ctrlKey||e.altKey||e.target.matches('input,textarea,select'))return;
  if(e.key==='Escape' && $('viewbox').classList.contains('expanded'))$('expand').click();
  if(e.key==='['||e.key===']'){e.preventDefault();step(e.key==='['?-1:1)}
});
for(const id of ['scope','search','sort','statusFilter']){
  $(id).addEventListener(id==='search'?'input':'change',()=>{
    if(id==='sort'||id==='scope')selected=null;
    if(id!=='sort')tab=-1;
    render();
  });
}
for(const r of ['crop','original']) $(r).onclick=()=>{
  if(ref===r)return;
  ref=r;
  if(current && tab!==-1 && category(current[ref])!==tab)tab=-1;
  if(current && !accepts(current))$('statusFilter').value='all';
  render();
};
$('sortOver').onclick=()=>{$('sort').value='over';selected=null;render()};
$('sortUnder').onclick=()=>{$('sort').value='under';selected=null;render()};
$('clear').onclick=()=>{$('search').value='';$('statusFilter').value='all';tab=-1;render()};
$('guide').onclick=()=>{$('help').showModal();$('help').scrollTop=0};
$('limits').onclick=()=>$('thresholds').showModal();
function setLimits(){
  over=Number($('ocut').value);under=Number($('ucut').value);
  if(current && tab!==-1 && category(current[ref])!==tab)tab=-1;
  render();
}
$('ocut').oninput=$('ucut').oninput=setLimits;
$('reset').onclick=()=>{$('ocut').value=$('ucut').value=10;setLimits()};
function saveReview(label,note){
  const id=ref+'/'+current.scene;
  if(!label&&!note)delete log[id];
  else log[id]={label,note,proposed:labels[category(current[ref])],over,under,time:new Date().toISOString()};
  try{localStorage.setItem(storageKey,JSON.stringify(log));stored=true}catch{stored=false}
  if(!accepts(current))selected=filtered[filtered.indexOf(current)+1]?.scene||filtered[filtered.indexOf(current)-1]?.scene;
  render();
  toast(stored?(label?'Saved · '+label:note?'Note saved':'Review cleared'):'Session only. Export CSV to keep your review.');
}
$('agree').onclick=()=>saveReview(labels[category(current[ref])],record(current).note||'');
$('edit').onclick=()=>{
  const r=record(current);
  $('reviewInfo').textContent=title(current)+' · '+current.scene+' · '+ref+' · Proposed '+labels[category(current[ref])]+' at '+over+'% over and '+under+'% under.';
  $('decision').value=r.label||'';$('note').value=r.note||'';$('review').showModal();
};
$('save').onclick=()=>{$('review').close();saveReview($('decision').value,$('note').value.trim())};
$('export').onclick=()=>{
  $('exportSet').innerHTML='<option value="shown">Filtered list · '+filtered.length+' rows</option><option value="scope">Scene set · '+scenes.filter(inScope).length+' rows</option><option value="reviews">All saved reviews and notes · '+Object.keys(log).length+' rows</option><option value="both">All scenes and both references · 320 rows</option>';
  $('exportSet').value=Object.keys(log).length?'reviews':filtered.length?'shown':'scope';
  $('exportSet').options[0].disabled=!filtered.length;
  $('exportSet').options[2].disabled=!Object.keys(log).length;
  $('csv').showModal();
};
$('download').onclick=()=>{
  const opts=$('exportSet').value;
  const out=[['release','scene','street','split','current','reference','over_pct','under_pct','over_cutoff_pct','under_cutoff_pct','computed','review','notes','computed_at_review','over_cutoff_at_review_pct','under_cutoff_at_review_pct','reviewed_utc','extra_cells','nearby_cells','gap_samples','solid_samples','direct_pct','two_views_pct','area_m2','retained_pct','cameras_outside','cameras','pano_range','inspector']];
  const sources=opts==='shown'?filtered:opts==='scope'?scenes.filter(inScope):scenes;
  for(const s of sources)for(const r of (opts==='shown'||opts==='scope'?[ref]:['crop','original'])){
    const m=s[r],v=record(s,r);
    if(opts==='reviews'&&!v.time)continue;
    out.push([study.publication.release,s.scene,title(s),s.split,s.eligible,r,m.extra*100,m.gap*100,over,under,labels[category(m)],v.label,v.note,v.proposed,v.over,v.under,v.time,m.extra_voxels,m.near_voxels,m.gap_samples,m.sample_n,m.direct*100,m.two_views*100,m.area_m2,100*m.area_m2/s.original.area_m2,m.outside_cameras,s.stations,s.pano_range,inspector(s.scene,r)]);
  }
  function quote(v){
    let text=String(v??'');
    if(/^\s*[=+@-]/.test(text))text="'"+text;
    return '"'+text.replaceAll('"','""')+'"';
  }
  const file=new Blob(['\ufeff'+out.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'});
  const a=document.createElement('a');a.href=URL.createObjectURL(file);a.download='GTAGeo-coverage-'+opts+'-'+over+'-'+under+'.csv';
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),30000);$('csv').close();
};

function details(){
  const s=current;
  let text='<div class="dialogtop"><h2>Measurement details</h2><button aria-label="Close">'+icon('close')+'</button></div><p>'+esc(title(s))+' · '+s.scene+'</p>';
  text+='<table><thead><tr><th>Reference</th><th>Crop</th><th>Original</th></tr></thead><tbody>';
  for(const [title,format] of [
    ['Classification',m=>labels[category(m)]],
    ['Solid area',m=>count(Math.round(m.area_m2))+' m²'],
    ['Solid samples',m=>count(m.sample_n)],
    ['Direct area',m=>pct(m.direct)],
    ['Cameras outside',m=>m.outside_cameras+' / '+s.stations],
    ['Farthest outside',m=>m.max_outside_m.toFixed(1)+' m'],
    ['Over · 20 m range',m=>pct(m.extra,3)],
    ['Over · 30 m range',m=>pct(m.extra_30m)],
    ['Over · All ranges',m=>pct(m.extra_all)],
    ['Under · 5 m gap',m=>pct(m.gap5)],
    ['Under · 10 m gap',m=>pct(m.gap,3)],
    ['Under · 15 m gap',m=>pct(m.gap15)]
  ])text+='<tr><td>'+title+'</td><td>'+format(s.crop)+'</td><td>'+format(s.original)+'</td></tr>';
  text+='</tbody></table><p>The highlighted rows drive the labels. Other ranges and gap distances show how sensitive the results are to those choices.</p>';
  const g=geometry[s.scene],n=g.counts.slice(0,ref==='crop'?3:6).reduce((a,b)=>a+b);
  text+='<p>The scores use '+count(s.pixels)+' valid depth pixel hits. '+s.pano_range+' of '+s.stations+' stations use reprojected panorama range. The preview draws from '+count(n)+' sampled solid points on the selected mesh.</p>';
  if(s.scene==='20190221_150216')text+='<h3>Northwest wall</h3><p>In the 40 × 33 m window centered at Inspector XYZ [−1465, 56.5, 519.9] m, zero of 290 samples had direct depth confirmation and 238 had gaps over 10 m. The nearest required axial depth from the front side was 124.13 m, beyond the 80 m depth limit. Inspector uses +X east, +Y up and +Z south.</p>';
  if(!g.captured)text+='<p>Inspector lists MapAnything only for this scene. The coverage measurements use the archived camera depths.</p>';
  const dialog=document.createElement('dialog');
  dialog.id='measurements';dialog.innerHTML=text;
  document.body.append(dialog);dialog.querySelector('button').onclick=()=>dialog.close();
  dialog.onclose=()=>dialog.remove();
  dialog.showModal();
}
$('plot').onclick=()=>{
  const dialog=$('chart'),box=$('plotbox');
  $('chartDescription').textContent=group.length+' scenes · '+(ref==='crop'?'Captured-depth crop':'Original mesh')+' · All classes in the current search and review filters';
  const ceil=v=>Math.min(100,Math.max(20,Math.ceil(v/10)*10));
  const xmax=ceil(Math.max(over,...group.map(s=>s[ref].extra*100)));
  const ymax=ceil(Math.max(under,...group.map(s=>s[ref].gap*100)));
  const X=v=>66+v*650/xmax,Y=v=>388-v*364/ymax;
  const colors=['#16846e','#e76924','#237acc','#8457bd'];
  let svg='<svg viewBox="0 0 740 450" xmlns="http://www.w3.org/2000/svg" font-family="Helvetica, sans-serif" font-size="13" fill="#51625d">';
  for(const [i,x1,x2,y1,y2] of [[0,0,over,0,under],[1,over,xmax,0,under],[2,0,over,under,ymax],[3,over,xmax,under,ymax]])
    svg+='<rect fill="'+colors[i]+'" opacity=".065" x="'+X(x1)+'" y="'+Y(y2)+'" width="'+(X(x2)-X(x1))+'" height="'+(Y(y1)-Y(y2))+'"/>';
  for(let i=0;i<=5;i++){
    const x=X(i*xmax/5),y=Y(i*ymax/5);
    svg+='<path d="M'+x+' 24V388M66 '+y+'H716" stroke="#dbe4e2"/><text x="'+x+'" y="410" text-anchor="middle">'+(i*xmax/5)+'%</text><text x="54" y="'+(y+5)+'" text-anchor="end">'+(i*ymax/5)+'%</text>';
  }
  svg+='<path d="M'+X(over)+' 24V388M66 '+Y(under)+'H716" stroke="#506662" stroke-dasharray="5 4" stroke-width="1.5"/><g font-size="15" text-anchor="middle" font-weight="600"><text x="391" y="442">Over · Extra coverage</text><text transform="translate(16 206) rotate(-90)">Under · Surface gap</text></g>';
  const info=s=>title(s)+' · '+s.scene+' · '+labels[category(s[ref])]+' · '+pct(s[ref].extra,2)+' over / '+pct(s[ref].gap,2)+' under';
  const ordered=[...group].sort((a,b)=>Number(a===current)-Number(b===current));
  for(const s of ordered){
    const m=s[ref],active=s===current;
    svg+='<circle role="button" tabindex="0" aria-label="'+esc(info(s))+'" cx="'+X(m.extra*100)+'" cy="'+Y(m.gap*100)+'" r="'+(active?7:5.4)+'" fill="'+colors[category(m)]+'" fill-opacity=".83" stroke="'+(active?'#162b26':'white')+'" stroke-width="'+(active?2.5:1)+'"/>';
  }
  box.innerHTML=svg+'</svg>';
  $('plotLabel').textContent=current?info(current):'Select a scene';
  box.querySelectorAll('circle').forEach((el,i)=>{
    el.onfocus=el.onpointerenter=()=>$('plotLabel').textContent=info(ordered[i]);
    el.onclick=()=>{selected=ordered[i].scene;tab=-1;dialog.close();render()};
    el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();el.onclick()}};
  });
  dialog.showModal();
};
render();
