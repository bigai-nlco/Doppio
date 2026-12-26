(function () {
  var mode="__MODE__", label="Doppio __ID__", size=__SIZE__, rail=__RAIL__;
  var doc, layer, group, old, i, p, t;
  function rgb(r,g,b){var c=new RGBColor();c.red=r;c.green=g;c.blue=b;return c;}
  var ink=rgb(23,32,42), red=rgb(211,46,35);
  // Illustrator permits duplicate layer and object names. Never choose the
  // first match when replacing a group or moving its paths on a timer.
  function owned(items) {
    var found, count=items.length;
    if(count>2048) return null;
    for(var n=0;n<count;n++) {
      var item=items[n];
      if(item.name!==label) continue;
      if(found || item.locked) return null;
      found=item;
    }
    return found;
  }
  function intact(g) {
    var paths=g.pathItems, texts=g.textFrames, railway=paths.length===65;
    if(paths.length!==(railway?65:64) || texts.length!==(railway?0:12)
        || g.pageItems.length!==paths.length+texts.length) return false;
    var expected={Case:4, Hour:2, Minute:2, Second:2}, n, item, name;
    if(railway) expected.Paddle=4;
    for(n=0;n<60;n++) expected["Index "+n]=2;
    for(n=0;n<paths.length;n++) {
      item=paths[n];name=item.name;
      if(item.locked || item.hidden || expected[name]!==item.pathPoints.length) return false;
      delete expected[name];
    }
    for(n=1;n<=texts.length;n++) expected["Hour "+n]=String(n);
    for(n=0;n<texts.length;n++) {
      item=texts[n];name=item.name;
      if(item.locked || item.hidden || expected[name]!==item.contents) return false;
      delete expected[name];
    }
    return true;
  }
  if (mode!=="create") {
    if(mode!=="style" && mode!=="tick") return "ERROR Unknown clock operation";
    doc=app.activeDocument;
    layer=owned(doc.layers);
    group=layer && layer.visible && owned(layer.groupItems);
    if(!group || group.hidden || !intact(group)) return "ERROR Clock changed or ambiguous. Inspect the artwork.";
    if(mode==="style") { old=group; group=null; }
  }
  var bounds, cx, cy, r;
  function pt(a,d) { a*=Math.PI/180; return [cx+r*d*Math.sin(a),cy+r*d*Math.cos(a)]; }
  function line(name,a,start,end,width,color) {
    var l=group.pathItems.add(); l.name=name; l.setEntirePath([pt(a,start),pt(a,end)]);
    l.filled=false;l.stroked=true;l.strokeWidth=r*width;l.strokeColor=color;
  }
  function drawFace() {
    p=group.pathItems.ellipse(cy+r,cx-r,r*2,r*2);p.name="Case";
    p.filled=true;p.fillColor=rgb(250,249,244);p.stroked=true;p.strokeWidth=r*0.04;p.strokeColor=ink;
    for(i=0;i<60;i++) line("Index "+i,6*i,i%5?0.89:(rail?0.68:0.84),0.95,i%5?0.012:0.042,ink);
    if (!rail) for(i=1;i<=12;i++){
      t=group.textFrames.add();t.contents=String(i);t.name="Hour "+i;
      t.textRange.characterAttributes.size=r*0.16;t.textRange.characterAttributes.fillColor=ink;
      p=pt(i*30,0.71);t.left=p[0]-t.width/2;t.top=p[1]+t.height/2;
    }
    line("Hour",0,-0.12,0.53,0.072,ink);
    line("Minute",0,-0.15,0.82,0.045,ink);
    line("Second",0,-0.19,0.87,0.016,red);
    if(rail){
      p=group.pathItems.ellipse(cy,cx,r*0.16,r*0.16);p.name="Paddle";p.filled=true;p.fillColor=red;p.stroked=false;
    }
  }
  function hand(name,a,tail,len) {
    var item=group.pathItems.getByName(name);
    var points=[pt(a,tail),pt(a,len)];
    item.setEntirePath(points);
    for(var n=0;n<2;n++) {
      var check=item.pathPoints[n].anchor;
      if(!(Math.abs(check[0]-points[n][0])+Math.abs(check[1]-points[n][1])<=0.1))
        throw Error("Readback");
    }
  }
  try {
    if(mode==="create") {
      doc=app.documents.add(DocumentColorSpace.RGB,size,size);
      layer=doc.layers.add();
      layer.name=label;
    }
    if(mode!=="tick") group=layer.groupItems.add();
    bounds=doc.artboards[0].artboardRect;
    cx=(bounds[0]+bounds[2])/2; cy=(bounds[1]+bounds[3])/2;
    r=Math.min(bounds[2]-bounds[0],bounds[1]-bounds[3])*0.45;
    if(mode!=="tick") drawFace();
    var now=new Date(), s=now.getSeconds(), m=now.getMinutes(), h=now.getHours();
    hand("Hour",30*(h%12)+m/2+s/120,-0.12,0.53);
    hand("Minute",6*m+0.1*s,-0.15,0.82);hand("Second",6*s,-0.19,0.87);
    if(group.pathItems.length===65) {
      t=group.pathItems.getByName("Paddle");p=pt(s*6,0.77);
      t.left=p[0]-t.width/2;t.top=p[1]+t.height/2;
    }
    if(mode!=="tick") {
      if(!intact(group)) throw Error("Incomplete clock");
      group.name=label;
    }
  } catch(error) {
    // Discard unfinished artwork on failure, keeping any prior group intact.
    if(mode!=="tick" && group) {
      try { group.remove(); } catch(e) {}
    }
    if(mode==="create" && layer) {
      try { layer.remove(); } catch(e) {}
    }
    return "ERROR Clock update failed. Inspect the artwork.";
  }
  if(old) old.remove();
  app.redraw();
  return "Verified hands at "+h+":"+m+":"+s+"; objects "+group.pageItems.length;
})()
