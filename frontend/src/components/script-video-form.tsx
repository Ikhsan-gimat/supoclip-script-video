"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/app/app-shell";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { uploadVideoFile, validateVideoSourceUrl } from "@/lib/video-upload";

export const EXAMPLE_PLAN = JSON.stringify({ version: 1, language: "en", music_volume: 0.1, music_ducking: true, scenes: [
  { id: "1", source_start: "00:10", source_end: "00:15", narration: "Watch this unexpected turn.", voice_offset: 0, playback_speed: 1, game_volume: 0.2, extend_end: "00:18", pause_after: 0, framing: { mode: "adaptive" }, keywords: ["unexpected"], sound_effects: [{ name: "impact", at: 0.5, volume: 0.3 }] },
  { id: "2", source_start: 2, source_end: 8, narration: "Here is how it all began.", voice_offset: 0, playback_speed: 1, game_volume: 0.3, pause_before: 0.5 },
] }, null, 2);

type SceneTiming = { id: string; source_start: number; source_end: number; audio_duration: number; duration: number; freeze: number; output_start: number; video_start: number; video_duration: number; carry: number; effective_speed: number };
type Preview = { token: string; duration: number; audio_duration: number; scenes: SceneTiming[]; warnings: string[]; alignment_confidence: Record<string, number> };

async function responseBody(response: Response) {
  const body = await response.json();
  if (!response.ok) {
    const detail = body.detail ?? body.error ?? "Request failed";
    throw new Error(typeof detail === "string" ? detail : detail.message ?? JSON.stringify(detail));
  }
  return body;
}

export function ScriptVideoForm({ styleOwner }: { styleOwner?: string } = {}) {
  const router = useRouter();
  const [source, setSource] = useState("");
  const [video, setVideo] = useState<File | null>(null);
  const [voice, setVoice] = useState<File | null>(null);
  const [music, setMusic] = useState<File | null>(null);
  const [plan, setPlan] = useState(EXAMPLE_PLAN);
  const [mode, setMode] = useState("json");
  const styleKey = styleOwner ? `supoclip:script-video:style:${styleOwner}` : null;
  const [generalStyle, setGeneralStyle] = useState("");
  const [brief, setBrief] = useState("");
  const [proposalId, setProposalId] = useState<string | null>(null);
  const [original, setOriginal] = useState<string | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [karaoke, setKaraoke] = useState(true);
  const [template, setTemplate] = useState("default");
  const [size, setSize] = useState(76);
  const [color, setColor] = useState("#FFFFFF");
  const [font, setFont] = useState("Poppins-ExtraBold");
  const [fit, setFit] = useState("adaptive");

  function invalidate() { setProposalId(null); setPreview(null); setError(""); }

  function resetDirection() {
    if (proposalId && original !== null) setPlan(original);
    setProposalId(null);
    setOriginal(null);
    setError("");
  }

  function selectMode(next: string) {
    if (next === "claude" && styleKey) {
      try { setGeneralStyle(localStorage.getItem(styleKey) ?? ""); } catch { /* Storage is optional. */ }
    }
    setMode(next);
  }

  function changeStyle(value: string) {
    resetDirection();
    setGeneralStyle(value);
    if (styleKey) {
      try { localStorage.setItem(styleKey, value); } catch { /* Still usable for this visit. */ }
    }
  }

  async function checkMaterials() {
    invalidate();
    try {
      const imported = JSON.parse(plan);
      if (!Array.isArray(imported.scenes) || !imported.scenes.length) throw new Error("JSON must contain scenes.");
      if (!voice) throw new Error("Upload one complete narration MP3 or WAV.");
      if (voice.size > 100*1024*1024 || (music && music.size > 100*1024*1024)) throw new Error("Audio files must be under 100 MB.");
      setBusy(video ? "Uploading source video…" : "Checking materials…");
      let sourceUrl = source.trim();
      if (!video && (!sourceUrl || sourceUrl === window.location.href) && typeof imported.source_video === "string") {
        sourceUrl = imported.source_video.trim();
      }
      if (!video && !sourceUrl.startsWith("upload://") && validateVideoSourceUrl(sourceUrl).source !== "youtube") {
        throw new Error("Enter the source YouTube video URL, or upload a video. The SupoClip page address is not a video source.");
      }
      const url = video ? await uploadVideoFile(video) : sourceUrl;
      setSource(url); setVideo(null);
      let musicToken = "";
      if (music) {
        setBusy("Uploading music…");
        const form = new FormData(); form.append("music", music);
        const body = await responseBody(await fetch("/api/tasks/script-to-video/music", { method: "POST", body: form }));
        musicToken = body.token;
      }
      setBusy("Aligning narration with local Whisper… This can take several minutes.");
      const form = new FormData();
      form.append("source", url); form.append("plan", plan); form.append("voice", voice);
      if (musicToken) form.append("music", musicToken);
      const body: Preview = await responseBody(await fetch("/api/tasks/script-to-video/preflight", { method: "POST", body: form }));
      setPreview(body);
      // Reuse the uploaded source when checking an edited plan.
      setSource(url); setVideo(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Check failed"); }
    finally { setBusy(""); }
  }

  async function requestDirection() {
    if (!preview) return;
    if (!window.confirm("Send selected frames, timed script, scene details and instructions to Striver for a paid Claude proposal? Only share material you have permission to send.")) return;
    setBusy("Preparing storyboards and requesting a Claude proposal…"); setError("");
    try {
      const result = await responseBody(await fetch("/api/tasks/script-to-video/direction", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: preview.token, brief, general_style: generalStyle, share_with_striver: true }),
      }));
      setOriginal(plan);
      setPlan(JSON.stringify(result.plan, null, 2));
      setProposalId(result.direction);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not prepare proposal"); }
    finally { setBusy(""); }
  }

  async function generate() {
    if (!preview) return;
    setBusy("Queueing render…"); setError("");
    try {
      const body = await responseBody(await fetch("/api/tasks/script-to-video/create", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: preview.token, ...(proposalId ? { direction: proposalId } : {}), fit, captions: { enabled, template, karaoke, size, color, font, y: 0.68, wordsPerLine: 3 } }),
      }));
      router.push(`/tasks/${body.task_id}`);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not start rendering"); }
    finally { setBusy(""); }
  }

  return <AppShell><main className="mx-auto max-w-4xl space-y-6 px-6 py-10">
    <Link href="/" className="text-sm text-muted-foreground">← All generation modes</Link>
    <div><h1 className="text-3xl font-bold">Script-to-Video</h1>
      <p className="mt-2 text-muted-foreground">Assemble gameplay from your JSON plan and one complete ElevenLabs narration file.</p></div>
    <fieldset disabled={Boolean(busy)} className="space-y-6 disabled:opacity-60">
      <section className="space-y-4 rounded-xl border p-5">
        <h2 className="font-semibold">1. Source video</h2>
        <label className="block space-y-2"><span>YouTube URL</span><Input aria-label="YouTube URL" value={source} placeholder="https://www.youtube.com/watch?v=…" onChange={e => { setSource(e.target.value); setVideo(null); setOriginal(null); invalidate(); }} /></label>
        <label className="block space-y-2"><span>Or upload a video</span><Input aria-label="Source video" type="file" accept="video/*" onChange={e => { setVideo(e.target.files?.[0] ?? null); setOriginal(null); invalidate(); }} /></label>
        {video && <p className="text-sm">Selected: {video.name}</p>}
      </section>
      <section className="space-y-4 rounded-xl border p-5">
        <h2 className="font-semibold">2. Edit plan</h2>
        <label>Planning mode <select aria-label="Planning mode" value={mode} onChange={e => selectMode(e.target.value)}>
          <option value="json">My JSON · local render</option><option value="claude">Claude · suggest an edit</option>
        </select></label>
        {mode === "claude" && <div className="space-y-2">
          <label className="block">General editing style<Textarea aria-label="General editing style" maxLength={2000}
            value={generalStyle} onChange={e => changeStyle(e.target.value)}
            placeholder="Hold shots through a phrase and reserve impacts for major beats." /></label>
          <p className="text-sm">Your general style is saved for this account in this browser. The video brief takes priority for the moments it describes.</p>
          <label className="block">Brief for this video<Textarea aria-label="Brief for this video" maxLength={2000}
            value={brief} placeholder="Keep both characters visible during the exchange. Hold the close-up through the last phrase."
            onChange={e => { resetDirection(); setBrief(e.target.value); }} /></label>
          <p className="text-sm">Check your selected scenes and narration below. Requesting a proposal sends sampled frames, timed script and both instructions to Claude via Striver API using the server’s paid API key.</p>
        </div>}
        {original !== null && <div className="space-y-2"><p>Claude’s proposal is in the JSON editor. Review it here before rendering. If you edit the JSON, check the materials again.</p>
          <Button type="button" onClick={() => { setPlan(original); setOriginal(null); invalidate(); }}>Restore my JSON</Button>
          <Button type="button" onClick={() => {
            const url = URL.createObjectURL(new Blob([plan], { type: "application/json" }));
            const link = document.createElement("a"); link.href = url; link.download = "script-video-plan.json"; link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          }}>Download edit plan</Button></div>}
        <p className="text-sm text-muted-foreground">Gemini plans support framing, sound_effects, music_accents and subtitle keywords. Local effects: impact, whoosh, riser, bass_hit and click. Free-text recommendations remain advisory. Scene order follows the JSON, including replays. Times accept seconds or MM:SS.</p>
        <label className="block space-y-2"><span>Import JSON file</span><Input type="file" accept=".json,application/json" onChange={async e => { const file = e.target.files?.[0]; if (file) { if (file.size > 1024*1024) { setError("JSON must be under 1 MB"); return; } setPlan(await file.text()); setOriginal(null); invalidate(); } }} /></label>
        <label className="block space-y-2"><span>Plan JSON</span><Textarea aria-label="Plan JSON" className="min-h-80 font-mono text-xs" value={plan} onChange={e => { setPlan(e.target.value); invalidate(); }} /></label>
      </section>
      <section className="space-y-4 rounded-xl border p-5">
        <h2 className="font-semibold">3. Audio</h2>
        <label className="block space-y-2"><span>Complete narration — MP3 / WAV (up to 100 MB, 10 minutes)</span><Input aria-label="Complete narration" type="file" accept=".mp3,.wav" onChange={e => { setVoice(e.target.files?.[0] ?? null); invalidate(); }} /></label>
        <label className="block space-y-2"><span>Background music (optional MP3 / WAV)</span><Input aria-label="Background music" type="file" accept=".mp3,.wav" onChange={e => { setMusic(e.target.files?.[0] ?? null); invalidate(); }} /></label>
      </section>
      <section className="space-y-4 rounded-xl border p-5">
        <h2 className="font-semibold">4. Captions and framing</h2>
        <label className="flex items-center gap-2"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />Script captions aligned to spoken words</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={karaoke} onChange={e => setKaraoke(e.target.checked)} />Highlight the spoken word</label>
        <div className="flex flex-wrap gap-4">
          <label>Template <select aria-label="Caption template" className="rounded border bg-background p-2" value={template} onChange={e => setTemplate(e.target.value)}><option value="default">Default</option><option value="hormozi">Hormozi</option><option value="minimal">Minimal</option><option value="tiktok">TikTok</option></select></label>
          <label>Font <select aria-label="Caption font" className="rounded border bg-background p-2" value={font} onChange={e => setFont(e.target.value)}><option>Poppins-ExtraBold</option><option>TikTokSans-Bold</option><option>TikTokSans-Regular</option><option>THEBOLDFONT</option></select></label>
          <label>Size <Input aria-label="Caption size" className="w-24" type="number" min={20} max={132} value={size} onChange={e => setSize(Number(e.target.value))} /></label>
          <label>Color <Input aria-label="Caption color" type="color" value={color} onChange={e => setColor(e.target.value)} /></label>
          <label>Framing <select aria-label="Framing" className="rounded border bg-background p-2" value={fit} onChange={e => setFit(e.target.value)}><option value="adaptive">Adaptive tracking / fit gameplay</option><option value="cover">Center crop</option><option value="contain">Fit gameplay</option></select></label>
        </div>
        <p className="text-sm text-muted-foreground">MP4 · 1080 × 1920 · H.264 / AAC. Adaptive framing tracks characters and objects locally. Wide action uses the full gameplay frame. Each scene’s JSON framing takes priority over this setting. Dark scenes are corrected locally. Captions sit above platform controls.</p>
        <p className="text-sm text-muted-foreground">Target: 45–60 seconds. Duration warnings never trim your narration or scenes. Scene quality warnings appear on the task page before rendering starts. Background music ducks during narration.</p>
      </section>
      <Button type="button" onClick={checkMaterials}>Check materials and duration</Button>
      {preview && <section className="space-y-4 rounded-xl border p-5" aria-label="Render preview">
        <h2 className="font-semibold">Render preview — {preview.duration.toFixed(2)} seconds</h2>
        <p>Narration duration (FFprobe): {preview.audio_duration.toFixed(2)} seconds</p>
        <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr><th>Scene</th><th>Source</th><th>Speech track</th><th>Video timeline</th><th>Narration starts</th><th>Video speed</th><th>Match</th></tr></thead><tbody>
          {preview.scenes.map(scene => <tr key={scene.id} className="border-t"><td className="py-3">{scene.id}</td><td>{scene.source_start.toFixed(2)}–{scene.source_end.toFixed(2)}s</td><td>{scene.audio_duration.toFixed(2)}s</td><td>{scene.video_start.toFixed(2)}s + {scene.video_duration.toFixed(2)}s</td><td>{scene.output_start.toFixed(2)}s</td><td>{scene.effective_speed.toFixed(2)}×</td><td>{Math.round(preview.alignment_confidence[scene.id]*100)}%</td></tr>)}
        </tbody></table></div>
        {preview.warnings.length > 0 && <div role="status" className="rounded border border-amber-500 p-3"><p className="font-medium">Review warnings before rendering</p><ul className="list-disc pl-5">{preview.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></div>}
        {mode === "claude" && original === null
          ? <Button type="button" onClick={requestDirection}>Request Claude proposal</Button>
          : <Button type="button" onClick={generate}>Generate Script-to-Video</Button>}
      </section>}
    </fieldset>
    {busy && <p role="status" aria-live="polite">{busy}</p>}
    {error && <p role="alert" className="whitespace-pre-line rounded border border-destructive p-4 text-destructive">{error}</p>}
  </main></AppShell>;
}
