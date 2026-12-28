'use strict';
// The signs, vertical FOV and lens model match projection.view_cam_dirs().
const PanoramaView = (() => {
  const rad = Math.PI / 180;
  const clamp = (v, min, max) => Math.max(min, Math.min(max, v));
  const wrap = angle => angle - 360 * Math.floor((angle + 180) / 360);
  const dot = (v, w) => v[0]*w[0] + v[1]*w[1] + v[2]*w[2];
  function axes(view) {
    const r=view.roll*rad, p=view.pitch*rad, y=-view.yaw*rad;
    const cr=Math.cos(r), sr=Math.sin(r), cp=Math.cos(p), sp=Math.sin(p), cy=Math.cos(y), sy=Math.sin(y);
    return [[cy*cr-sy*sp*sr, cp*sr, -sy*cr-cy*sp*sr],
            [-cy*sr-sy*sp*cr,cp*cr, sy*sr-cy*sp*cr], [sy*cp, sp, cy*cp]];
  }
  function cameraRay(view, ratio, u, v) {
    const half=Math.tan(view.fov*rad/2), a=(2*u-1)*ratio*half, b=(1-2*v)*half;
    const r=Math.hypot(a,b);
    if(r<1e-10) return [0,0,1];
    const theta=Math.atan(r)+Math.asin(r*view.distortion/Math.sqrt(1+r*r));
    const scale=Math.sin(theta)/r;
    return [a*scale,b*scale,Math.cos(theta)];
  }
  function point(view, ratio, u, v) {
    const [a,b,c]=cameraRay(view,ratio,u,v),[x,y,z]=axes(view);
    const ray=x.map((n,i)=>n*a+y[i]*b+z[i]*c);
    return {yaw:-Math.atan2(ray[0],ray[2])/rad,pitch:Math.asin(clamp(ray[1],-1,1))/rad};
  }
  function locate(view, ratio, direction) {
    const p=direction.pitch*rad, y=-direction.yaw*rad;
    const ray=[Math.sin(y)*Math.cos(p),Math.sin(p),Math.cos(y)*Math.cos(p)];
    const [x,yAxis,z]=axes(view);
    const denom=(dot(z,ray)+view.distortion)*Math.tan(view.fov*rad/2)*2;
    if (denom<=1e-7) return null;
    const u=.5+dot(x,ray)/denom/ratio, v=.5-dot(yAxis,ray)/denom;
    return u<0||u>1||v<0||v>1 ? null : {u,v};
  }
  // Keep the picked ray under the cursor, including when banking or zooming over the seam.
  function anchor(view, ratio, uv, picked) {
    const [a,b,z]=cameraRay(view,ratio,uv.u,uv.v), r=view.roll*rad;
    const x=a*Math.cos(r)-b*Math.sin(r), y=a*Math.sin(r)+b*Math.cos(r);
    const alpha=Math.atan2(y,z)/rad;
    const beta=Math.asin(clamp(Math.sin(picked.pitch*rad)/Math.max(1e-9,Math.hypot(y,z)),-1,1))/rad;
    const candidates=[wrap(beta-alpha),wrap(180-beta-alpha)];
    const pitch=clamp(candidates.sort((l,r)=>Math.abs(l-view.pitch)-Math.abs(r-view.pitch))[0],-90,90);
    const local=Math.atan2(x,z*Math.cos(pitch*rad)-y*Math.sin(pitch*rad))/rad;
    return {...view,pitch,yaw:wrap(picked.yaw+local)};
  }

  function gpu(canvas) {
    const gl=canvas.getContext('webgl',{alpha:false,antialias:false,preserveDrawingBuffer:true});
    if (!gl) return null;
    const program=gl.createProgram();
    function compile(type, code) {
      const shader=gl.createShader(type);
      gl.shaderSource(shader,code); gl.compileShader(shader);
      if (!gl.getShaderParameter(shader,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(shader));
      gl.attachShader(program,shader);
      gl.deleteShader(shader);
    }
    compile(gl.VERTEX_SHADER,`
      attribute vec2 pos;
      varying vec2 screen;
      void main() {
        screen = pos;
        gl_Position = vec4(pos,0.,1.);
      }`);
    compile(gl.FRAGMENT_SHADER,`
      precision highp float;
      uniform mat3 basis;
      uniform vec3 lens;
      uniform sampler2D image;
      varying vec2 screen;
      void main() {
        vec2 ab=screen*vec2(lens.x,1.)*lens.y;
        float r=length(ab);
        float theta=atan(r)+asin(clamp(r*lens.z*inversesqrt(1.+r*r),-1.,1.));
        vec3 dir=basis*vec3(ab*(sin(theta)/max(r,0.000001)),cos(theta));
        vec2 uv=vec2(.5+atan(dir.x,dir.z)/6.28318530718,.5-asin(clamp(dir.y,-1.,1.))/3.14159265359);
        gl_FragColor=texture2D(image,uv);
      }`);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(program));
    gl.useProgram(program);
    const buffer=gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
    gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
    const pos=gl.getAttribLocation(program,'pos');
    gl.enableVertexAttribArray(pos);
    gl.vertexAttribPointer(pos,2,gl.FLOAT,false,0,0);
    const basis=gl.getUniformLocation(program,'basis'),lens=gl.getUniformLocation(program,'lens');
    const texture=gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D,texture);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    return {
      load(image) {
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,image);
      },
      paint(view,ratio) {
        if(gl.isContextLost())throw Error('图形加速中断，请重新取景');
        gl.viewport(0,0,canvas.width,canvas.height);
        gl.uniformMatrix3fv(basis,false,axes(view).flat());
        gl.uniform3f(lens,ratio,Math.tan(view.fov*rad/2),view.distortion);
        gl.drawArrays(gl.TRIANGLES,0,3);
      }
    };
  }
  // A local software path keeps interactive framing usable on systems with WebGL disabled.
  function software(canvas) {
    const ctx=canvas.getContext('2d',{alpha:false});
    let pixels, width, height, rays, previous;
    return {
      load(image) {
        const source=document.createElement('canvas');
        width=source.width=image.width; height=source.height=image.height;
        const src=source.getContext('2d');
        src.drawImage(image,0,0);
        pixels=new Uint32Array(src.getImageData(0,0,width,height).data.buffer);
      },
      paint(view,ratio) {
        const w=canvas.width,h=canvas.height, image=ctx.createImageData(w,h);
        const dest=new Uint32Array(image.data.buffer), [a,b,c]=axes(view);
        const key=[w,h,ratio,view.fov,view.distortion].join('/');
        if(previous!==key){
          rays=new Float32Array(w*h*3);
          for(let j=0;j<h;j++)for(let i=0;i<w;i++){
            rays.set(cameraRay(view,ratio,(i+.5)/w,(j+.5)/h),3*(j*w+i));
          }
          previous=key;
        }
        for(let i=0,k=0;i<w*h;i++,k+=3) {
          const u=rays[k],v=rays[k+1],r=rays[k+2];
          const x=a[0]*u+b[0]*v+c[0]*r, y=a[1]*u+b[1]*v+c[1]*r, z=a[2]*u+b[2]*v+c[2]*r;
          const col=Math.floor(width*(.5+Math.atan2(x,z)/(2*Math.PI)))%width;
          const row=Math.min(height-1,Math.floor(height*(.5-Math.asin(clamp(y,-1,1))/Math.PI)));
          dest[i]=pixels[row*width+col];
        }
        ctx.putImageData(image,0,0);
      }
    };
  }
  function create(container) {
    let canvas=document.createElement('canvas'),renderer;
    try { renderer=gpu(canvas) } catch { canvas=document.createElement('canvas') }
    const max=renderer?1440:640;
    container.prepend(canvas);
    canvas.dataset.renderer=renderer?'webgl':'canvas';
    if(!renderer)renderer=software(canvas);
    return {
      load(image,ratio) {
        canvas.width=Math.round(max*Math.min(1,ratio));
        canvas.height=Math.round(max/Math.max(1,ratio));
        renderer.load(image);
      },
      paint:renderer.paint
    };
  }
  return {point,locate,anchor,create,clamp,wrap};
})();
if (typeof module!=='undefined') module.exports=PanoramaView;
