// The display samples and the full-precision statistics are separate.
const $ = id => document.getElementById(id);
const geometry = JSON.parse($('geo').textContent);
$('geo').remove();
const poses = {
  '20190126_124517':[147.4,44.4,81,[-151.112,215.178,-499.169],11],
  '20190221_150216':[136.8,60.4,75,[-1616.520,232.467,454.962],53],
  '20190127_165303':[84.6,40.3,75,[2197.055,174.807,-4922.889],1],
  '20190126_132037':[332.6,49.1,75,[23.527,124.923,436.172],1],
};
function inspector(scene,ref) {
  const g=geometry[scene], p=poses[scene];
  const url=new URL('http://g14w:8771/inspector/');
  url.searchParams.set('scene',g.sid);
  url.searchParams.set('reconstruction',g.captured?'captured-depth':'mapanything-depth');
  const params=new URLSearchParams({layer:'mesh',meshSource:ref==='crop'?'capture-hull':'original',rigs:'1',comparison:'split'});
  if(p) {
    const [heading,pitch,fov,position,n]=p;
    params.set('pano',g.ids[n-1]);
    params.set('fov',fov);
    params.set('heading',heading);
    params.set('pitch',-pitch);
    params.set('flight',JSON.stringify({heading,pitch:-pitch,position,follow:true}));
  }
  url.hash=params;
  return url.href;
}
function createView(){
  const canvas=$('view'),ctx=canvas.getContext('2d',{alpha:false});
  const dots=document.createElement('canvas'), dc=dots.getContext('2d');
  const layers=[
    ['extra','Over','#ff863e','Nearby depth cells more than 5 m beyond the footprint'],
    ['gap','Under','#45b5ff','Solid samples more than 10 m from depth confirmation'],
    ['direct','Confirmed','#d6e6e5','Solid samples with direct depth agreement'],
    ['near','Within 10 m','#6f868e','Unconfirmed samples within 10 m of confirmation'],
    ['depth','Nearby depth','#69e5af','Other qualifying nearby observations, including vegetation'],
    ['cam','Cameras','#fff','Show camera centers. An orange center indicates a station over 5 m outside.'],
    ['outline','Footprint','#fff','Horizontal boundary of this mesh hull']
  ];
  const enabled=new Set(layers.map(l=>l[0]).filter(l=>l!=='depth'));
  const colors=Object.fromEntries(layers.map(([id,label,hex])=>[id,[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16))]));
  for (const [id,label,hex,desc] of layers){
    const btn=document.createElement('button');
    btn.title=desc;
    btn.innerHTML='<i class="'+id+'" style="--key:'+hex+'"></i>'+label;
    btn.setAttribute('aria-pressed',enabled.has(id));
    btn.onclick=()=>{
      if(enabled.has(id)) enabled.delete(id); else enabled.add(id);
      btn.setAttribute('aria-pressed',enabled.has(id));
      drawSoon();
    };
    $('layers').append(btn);
  }
  let key,ref,g,cloud,groups,polygon,floor,mid,range,markers=[],heading,pitch,zoom=1,dx=0,dy=0,plan=false;
  let frame=0,drag=null,boundsDirty=true,baseScale=1,w=0,h=0,dpr=1,image,depth;
  function load(scene,r){
    if(key===scene && ref===r) return;
    const same=key===scene;
    key=scene;ref=r;g=geometry[key];
    polygon=g[r];
    const bin=atob(g.points), bytes=new Uint8Array(bin.length);
    for(let i=0;i<bin.length;i++) bytes[i]=bin.charCodeAt(i);
    const data=new DataView(bytes.buffer);
    cloud=new Float32Array(bin.length/4*3);
    groups=[];
    const lo=[Infinity,Infinity,Infinity],hi=[-Infinity,-Infinity,-Infinity];
    function include(x,y,z){
      lo[0]=Math.min(lo[0],x); lo[1]=Math.min(lo[1],y); lo[2]=Math.min(lo[2],z);
      hi[0]=Math.max(hi[0],x); hi[1]=Math.max(hi[1],y); hi[2]=Math.max(hi[2],z);
    }
    let n=0;
    g.counts.forEach((count,i)=>{
      let id;
      if(i<6) id=i>=3 && ref==='crop'?null:['near','direct','gap'][i%3];
      else id=((i-6)&(ref==='crop'?1:2))?'extra':'depth';
      const start=n*3;
      for(let j=0;j<count;j++,n++){
        if(!id) continue;
        const v=data.getUint32(n*4,true);
        const x=cloud[3*n]=g.origin[0]+(v&2047)*g.unit[0];
        const y=cloud[3*n+1]=g.origin[1]+((v>>>11)&2047)*g.unit[1];
        const z=cloud[3*n+2]=g.origin[2]+(v>>>22)*g.unit[2];
        include(x,y,z);
      }
      if(id && count) groups.push({id,start,end:n*3});
    });
    g.cams.forEach(c=>include(c[0],c[1],c[2]));
    floor=lo[2];
    polygon.forEach(c=>include(c[0],c[1],floor));
    mid=lo.map((v,i)=>(v+hi[i])/2);
    range=Math.hypot(...hi.map((v,i)=>v-lo[i]));
    $('wall').hidden=key!=='20190221_150216';
    if(!same)$('wall').setAttribute('aria-pressed',false);
    if(same) recenter(); else reset(plan);
  }
  function recenter(){
    zoom=1;dx=dy=0;boundsDirty=true;$('tip').hidden=true;drawSoon();
  }
  function reset(top){
    plan=top;
    heading=top?0:(poses[key]?.[0]??32);
    pitch=top?90:(poses[key]?.[1]??47);
    recenter();
  }
  function drawSoon(){
    if(!frame) frame=requestAnimationFrame(draw);
  }
  function draw(){
    frame=0;
    if(!key || !canvas.clientWidth || !canvas.clientHeight) return;
    if(w!==canvas.clientWidth || h!==canvas.clientHeight || dpr!==Math.min(devicePixelRatio,2)){
      w=canvas.clientWidth;h=canvas.clientHeight;dpr=Math.min(devicePixelRatio,2);
      const W=canvas.width=dots.width=Math.round(w*dpr),H=canvas.height=dots.height=Math.round(h*dpr);
      ctx.setTransform(dpr,0,0,dpr,0,0);
      image=dc.createImageData(W,H);depth=new Float32Array(W*H);
      boundsDirty=true;
    }
    $('orbit').setAttribute('aria-pressed',!plan);
    $('plan').setAttribute('aria-pressed',plan);
    const help=plan?'Drag to pan  ·  Scroll to zoom':'Drag to orbit  ·  Shift + drag to pan  ·  Scroll to zoom';
    if($('hint').textContent!==help)$('hint').textContent=help;
    const angle=heading*Math.PI/180,elevation=pitch*Math.PI/180;
    const a=Math.cos(angle),b=Math.sin(angle),sn=Math.sin(elevation),cs=Math.cos(elevation);
    const [mx,my,mz]=mid;
    const uv=(x,y,z)=>[a*(x-mx)-b*(y-my),-sn*(b*(x-mx)+a*(y-my))-cs*(z-mz)];
    let ox=w/2+dx,oy=h/2+dy+2;
    if(boundsDirty){
      let l=Infinity,t=Infinity,r=-Infinity,bottom=-Infinity;
      function extent(x,y,z){
        const [u,v]=uv(x,y,z);
        l=Math.min(l,u);r=Math.max(r,u);t=Math.min(t,v);bottom=Math.max(bottom,v);
      }
      for(const group of groups){
        for(let i=group.start;i<group.end;i+=3) extent(cloud[i],cloud[i+1],cloud[i+2]);
      }
      for(const [x,y] of polygon) extent(x,y,floor);
      for(const [x,y,z] of g.cams) extent(x,y,z);
      baseScale=Math.max(.01,Math.min((w-64)/Math.max(1,r-l),(h-(w>600?68:104))/Math.max(1,bottom-t)));
      dx=-(r+l)*baseScale/2;dy=-(bottom+t)*baseScale/2;
      ox=w/2+dx;oy=h/2+dy+2;
      boundsDirty=false;
    }
    const s=baseScale*zoom;
    const project=(x,y,z)=>{const [u,v]=uv(x,y,z);return [ox+s*u,oy+s*v]};
    const grad=ctx.createRadialGradient(w*.5,h*.47,0,w*.5,h*.47,Math.max(w,h)*.69);
    grad.addColorStop(0,'#1a3036');grad.addColorStop(1,'#0a171c');ctx.fillStyle=grad;ctx.fillRect(0,0,w,h);
    const roundStep=v=>{const q=10**Math.floor(Math.log10(v)); return q*([1,2,5,10].find(n=>q*n>=v)||10)};
    const tick=roundStep(31/s);
    const origin=project(mx,my,floor);
    if(sn>.08){
      const u=(w/2-origin[0])/s,v=(origin[1]-h/2)/(s*sn);
      const x0=Math.round((mx+a*u+b*v)/tick)*tick,y0=Math.round((my-b*u+a*v)/tick)*tick;
      const limit=Math.min(300,Math.ceil((w+h)/(tick*s*sn)));
      const len=limit*tick;
      ctx.beginPath();
      for(let i=-limit;i<=limit;i++){
        ctx.moveTo(...project(x0+i*tick,y0-len,floor));ctx.lineTo(...project(x0+i*tick,y0+len,floor));
        ctx.moveTo(...project(x0-len,y0+i*tick,floor));ctx.lineTo(...project(x0+len,y0+i*tick,floor));
      }
      ctx.lineWidth=.7;ctx.strokeStyle='#94b8c01b';ctx.stroke();
    }
    if(enabled.has('outline')){
      ctx.beginPath();
      polygon.forEach(([x,y],i)=>ctx[i?'lineTo':'moveTo'](...project(x,y,floor)));
      ctx.closePath();ctx.fillStyle='#80c2d40d';ctx.fill();
      ctx.lineWidth=1.15;ctx.strokeStyle='#c4dce4af';ctx.setLineDash([5,4]);ctx.stroke();ctx.setLineDash([]);
    }
    // Depth test square point splats in a reusable buffer, then composite over the grid.
    const W=dots.width,H=dots.height,pixels=image.data;
    pixels.fill(0);depth.fill(-Infinity);
    const size=Math.max(1.35,Math.min(3.3,Math.sqrt(w*h/90000)))*Math.pow(zoom,.33);
    for(const {id,start,end} of groups){
      if(!enabled.has(id)) continue;
      const [red,green,blue]=colors[id];
      const width=Math.max(1,Math.min(10,Math.round(size*dpr*({extra:1.24,depth:.82,near:.72,direct:.98,gap:1.18}[id]))));
      const half=width*.5;
      for(let i=start;i<end;i+=3){
        const x=cloud[i]-mx,y=cloud[i+1]-my,z=cloud[i+2]-mz;
        const along=b*x+a*y;
        const xx=Math.round((ox+s*(a*x-b*y))*dpr-half),yy=Math.round((oy-s*(sn*along+cs*z))*dpr-half);
        if(xx<0||yy<0||xx+width>W||yy+width>H) continue;
        const d=sn*z-cs*along;
        const shade=Math.max(.6,Math.min(1.18,.95+.32*d/range+.49*z/range));
        for(let j=0;j<width;j++){
          const off=xx+W*(yy+j);
          for(let k=off;k<off+width;k++){
            if(depth[k]>d)continue;
            depth[k]=d;
            pixels[4*k]=red*shade;pixels[4*k+1]=green*shade;pixels[4*k+2]=blue*shade;
            pixels[4*k+3]=id==='near'?176:247;
          }
        }
      }
    }
    dc.putImageData(image,0,0);ctx.drawImage(dots,0,0,w,h);
    markers=[];
    if(enabled.has('cam')){
      const radius=g.cams.length>40?2.75:3.6;
      g.cams.forEach((camera,i)=>{
        const [x,y]=project(...camera),dist=camera[ref==='crop'?3:4];
        markers.push({x,y,dist,i});
        ctx.beginPath();ctx.arc(x,y,radius+.95,0,Math.PI*2);
        ctx.fillStyle='#0a1c22';ctx.fill();ctx.strokeStyle='#0a1c22';ctx.lineWidth=1.5;ctx.stroke();
        ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.strokeStyle='#fff';ctx.lineWidth=1.55;ctx.stroke();
        if(dist>5){ctx.fillStyle='#ff893e';ctx.fill()}
      });
    }
    if(!$('wall').hidden && $('wall').getAttribute('aria-pressed')==='true'){
      const wall=[-1465,-519.9,56.5], half=20/Math.hypot(1,.69);
      const [wx,wy]=project(...wall);
      if(wx>=0 && wx<=w && wy>=0 && wy<=h){
      ctx.beginPath();
      for(const [k,z] of [[-1,-1],[1,-1],[1,1],[-1,1]]){
        ctx.lineTo(...project(wall[0]+k*half,wall[1]+k*half*.69,wall[2]+z*16.5));
      }
      ctx.closePath();ctx.lineWidth=2.2;ctx.strokeStyle='#ddff89';ctx.stroke();
      const x=wx,y=wy;
      const anchor=x<w/2?Math.max(85,x-182):Math.min(w-85,x+182);
      const top=y>h/2?Math.max(w<480?110:80,y-75):Math.min(h-70,y+75);
      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(anchor,top);ctx.lineWidth=1;ctx.stroke();
      ctx.fillStyle='#dfff9a';ctx.fillRect(anchor-76,top-21,152,39);
      ctx.textAlign='center';ctx.font='bold 12px Helvetica';ctx.fillStyle='#12312e';ctx.fillText('Northwest wall',anchor,top-6);
      ctx.font='11px Helvetica';ctx.fillText('0 / 290 directly confirmed',anchor,top+9);
      }
    }
    ctx.save();ctx.translate(36,h-34);ctx.rotate(-angle);
    ctx.fillStyle='#d2f5a0';ctx.beginPath();ctx.moveTo(0,-12);ctx.lineTo(-6,7);ctx.lineTo(0,4);ctx.lineTo(6,7);ctx.closePath();ctx.fill();
    ctx.translate(0,-20);ctx.rotate(angle);ctx.textAlign='center';ctx.font='bold 11px Helvetica';ctx.fillText('N',0,4);ctx.restore();
    const bar=roundStep(37/s),right=w-20;
    ctx.beginPath();ctx.moveTo(right-bar*s,h-24);ctx.lineTo(right-bar*s,h-19);ctx.lineTo(right,h-19);ctx.lineTo(right,h-24);ctx.strokeStyle='#dce8e8';ctx.lineWidth=1.25;ctx.stroke();
    ctx.textAlign='center';ctx.fillStyle='#dce8e8';ctx.font='11px Menlo, monospace';ctx.fillText(Number(bar.toPrecision(3))+' m',right-bar*s/2,h-30);
  }
  function magnify(f,x=w/2,y=h/2){
    const next=Math.min(18,Math.max(.28,zoom*f)),factor=next/zoom;
    dx=dx*factor+(x-w/2)*(1-factor);dy=dy*factor+(y-h/2-2)*(1-factor);zoom=next;
    $('tip').hidden=true;drawSoon();
  }
  function rotate(x,y){
    plan=false;heading=(heading+x)%360;pitch=Math.min(90,Math.max(-30,pitch+y));drawSoon();
  }
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,pan:e.shiftKey||e.button===2||plan};$('tip').hidden=true;
  };
  canvas.onpointermove=e=>{
    if(drag){
      const x=e.clientX-drag.x,y=e.clientY-drag.y;
      drag.x=e.clientX;drag.y=e.clientY;
      if(drag.pan){dx+=x;dy+=y;drawSoon()}else rotate(-x*.42,y*.38);
      return;
    }
    const tip=$('tip');
    let closest=null,dist=10;
    for(const m of markers){
      const d=Math.hypot(e.offsetX-m.x,e.offsetY-m.y);
      if(d<dist){closest=m;dist=d}
    }
    tip.hidden=!closest;
    if(!closest)return;
    const {i,x,y,dist:offset}=closest;
    tip.textContent='P'+String(i+1).padStart(2,'0')+' · '+g.ids[i]+'\n'+(offset?offset.toFixed(1)+' m outside footprint':'Inside footprint');
    tip.style.left=Math.max(3,Math.min(w-tip.offsetWidth-4,x+12))+'px';
    tip.style.top=Math.max(4,y-tip.offsetHeight-10)+'px';
  };
  canvas.onlostpointercapture=()=>{drag=null};
  canvas.onpointerleave=()=>{$('tip').hidden=true};
  canvas.oncontextmenu=e=>e.preventDefault();
  canvas.addEventListener('wheel',e=>{e.preventDefault();magnify(Math.exp(-e.deltaY*(e.deltaMode?0.04:0.0019)),e.offsetX,e.offsetY)},{passive:false});
  canvas.onkeydown=e=>{
    const action={ArrowLeft:()=>rotate(-10,0),ArrowRight:()=>rotate(10,0),ArrowUp:()=>rotate(0,8),ArrowDown:()=>rotate(0,-8),'+':()=>magnify(1.25),'-':()=>magnify(.8),Home:()=>reset(plan)}[e.key];
    if(action){e.preventDefault();action()}
  };
  $('wall').onclick=()=>{
    $('wall').setAttribute('aria-pressed',$('wall').getAttribute('aria-pressed')!=='true');
    drawSoon();
  };
  $('plus').onclick=()=>magnify(1.3);$('minus').onclick=()=>magnify(1/1.3);
  $('orbit').onclick=()=>reset(false);$('plan').onclick=()=>reset(true);$('fit').onclick=()=>reset(plan);
  $('expand').onclick=()=>{
    const active=$('viewbox').classList.toggle('expanded');
    $('expand').title=active?'Exit expanded view':'Expand preview';
    $('expand').setAttribute('aria-label',$('expand').title);
    $('expand').setAttribute('aria-pressed',active);
    canvas.focus({preventScroll:true});
  };
  new ResizeObserver(()=>{if(canvas.clientWidth&&canvas.clientHeight)drawSoon()}).observe(canvas);
  return {load};
}
