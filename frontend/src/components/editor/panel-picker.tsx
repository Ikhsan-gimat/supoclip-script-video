"use client";
import { useRef, useState } from "react";
import type { Framing, PanelBox } from "@/lib/editor/document";

export function PanelPicker({frame, endpoint, time, change}: {
  frame: Framing; endpoint: string; time: number; change: (patch: Partial<Framing>) => void;
}) {
  const [target,setTarget] = useState<"cameraBox"|"gameBox">("cameraBox");
  const [drag,setDrag] = useState<PanelBox|null>(null);
  const origin = useRef<number[]|null>(null);
  const modes = [["off","Обычный кадр"],["top","Вебка + игра"],["half","50 / 50"],
    ["bottom","Игра сверху"],["game","Только игра"],["camera","Только вебка"]] as const;
  const point = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    return [Math.min(1,Math.max(0,(e.clientX-r.left)/r.width)),Math.min(1,Math.max(0,(e.clientY-r.top)/r.height))];
  };
  const bounds = (a:number[], b:number[]) => ({x:Math.min(a[0],b[0]),y:Math.min(a[1],b[1]),w:Math.abs(a[0]-b[0]),h:Math.abs(a[1]-b[1])});
  const box = drag ?? frame[target];
  return <fieldset className="space-y-2"><legend className="font-medium">Компоновка клипа</legend>
    <div className="grid grid-cols-3 gap-1">{modes.map(([mode,label]) =>
      <button key={mode} type="button" aria-pressed={(frame.panels ?? "off")===mode} className="rounded border p-1 text-xs aria-pressed:bg-primary aria-pressed:text-primary-foreground"
        onClick={()=>change(mode==="off"?{panels:mode}:{panels:mode,aspect:"vertical",fit:"contain"})}>{label}</button>)}</div>
    {frame.panels && frame.panels!=="off" && <>
      <label>Выделить область <select value={target} onChange={e=>setTarget(e.target.value as typeof target)}>
        <option value="cameraBox">Вебка</option><option value="gameBox">Игра</option></select></label>
      <p className="text-xs">Протяни рамку по исходному кадру.</p>
      <div className="relative cursor-crosshair touch-none select-none" onPointerDown={e=>{
        origin.current=point(e); e.currentTarget.setPointerCapture(e.pointerId);
      }} onPointerMove={e=>{if(origin.current)setDrag(bounds(origin.current,point(e)));}}
      onPointerCancel={()=>{origin.current=null;setDrag(null);}}
      onPointerUp={e=>{if(origin.current){const b=bounds(origin.current,point(e));if(b.w>=.02&&b.h>=.02)change({[target]:b});}origin.current=null;setDrag(null);}}>
        <video className="block w-full pointer-events-none" src={endpoint+"/media/clean.mp4"} muted preload="auto" playsInline
          onLoadedMetadata={e=>{e.currentTarget.currentTime=Math.min(time,e.currentTarget.duration);}}/>
        {box && <span className="absolute pointer-events-none border-2 border-violet-400 bg-violet-400/20" style={{left:box.x*100+"%",top:box.y*100+"%",width:box.w*100+"%",height:box.h*100+"%"}}/>}
      </div>
    </>}
  </fieldset>;
}
