import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { ScriptVideoForm } from "./script-video-form";

const { push } = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/components/app/app-shell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("@/lib/video-upload", () => ({ uploadVideoFile: vi.fn(async () => "upload://demo.mp4"), validateVideoSourceUrl: (url: string) => url.startsWith("https://www.youtube.com/watch?v=") ? { source: "youtube" } : { error: "Invalid URL" } }));

beforeEach(() => { vi.restoreAllMocks(); push.mockReset(); });

test("requires the single narration file before preflight", async () => {
  const fetchMock = vi.spyOn(global, "fetch");
  render(<ScriptVideoForm />);
  fireEvent.click(screen.getByText("Check materials and duration"));
  expect(await screen.findByRole("alert")).toHaveTextContent("one complete narration");
  expect(fetchMock).not.toHaveBeenCalled();
});

test("shows measured scene timing and warnings, submits captions, invalidates an edited plan", async () => {
  const fetchMock = vi.spyOn(global, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({
    token: "preview", duration: 12.2, audio_duration: 11.7,
    scenes: [{ id: "1", source_start: 10, source_end: 15, audio_duration: 11.7, duration: 12.2, freeze: 7.2, output_start: 0, video_start: 0, video_duration: 12.2, carry: 0, effective_speed: .41 }],
    warnings: ["Scene 1: freeze last frame for 7.2s"], alignment_confidence: { "1": .9 },
  }))).mockResolvedValueOnce(new Response(JSON.stringify({ task_id: "demo-task" })));
  render(<ScriptVideoForm />);
  fireEvent.change(screen.getByLabelText("YouTube URL"), { target: { value: "https://www.youtube.com/watch?v=dQw4w9WgXcQ" } });
  fireEvent.change(screen.getByLabelText("Complete narration"), { target: { files: [new File(["audio"], "voice.wav", { type: "audio/wav" })] } });
  fireEvent.click(screen.getByText("Check materials and duration"));
  expect(await screen.findByLabelText("Render preview")).toHaveTextContent("12.20 seconds");
  expect(screen.getByLabelText("Render preview")).toHaveTextContent("11.70 seconds");
  expect(screen.getByText("Scene 1: freeze last frame for 7.2s")).toBeInTheDocument();
  const form = fetchMock.mock.calls[0][1]?.body as FormData;
  expect(form.get("voice")).toBeInstanceOf(File);
  expect(form.has("voices")).toBe(false);
  fireEvent.click(screen.getByText("Generate Script-to-Video"));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/tasks/demo-task"));
  expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toMatchObject({ token: "preview", captions: { enabled: true, size: 76, y: 0.68, wordsPerLine: 3 }, fit: "adaptive" });
  fireEvent.change(screen.getByLabelText("Plan JSON"), { target: { value: "{}" } });
  expect(screen.queryByLabelText("Render preview")).not.toBeInTheDocument();
});

test("uses the plan video URL when the source field contains the current app page address", async () => {
  const fetchMock = vi.spyOn(global, "fetch").mockResolvedValue(new Response(JSON.stringify({
    token: "preview", duration: 1, audio_duration: 1, scenes: [], warnings: [], alignment_confidence: {},
  })));
  render(<ScriptVideoForm />);
  fireEvent.change(screen.getByLabelText("YouTube URL"), { target: { value: window.location.href } });
  fireEvent.change(screen.getByLabelText("Plan JSON"), { target: { value: JSON.stringify({
    source_video: "https://www.youtube.com/watch?v=EFLcrYJEkpc", scenes: [{ id: 1, narration: "Demo" }],
  }) } });
  fireEvent.change(screen.getByLabelText("Complete narration"), { target: { files: [new File(["audio"], "voice.wav")] } });
  fireEvent.click(screen.getByText("Check materials and duration"));
  await screen.findByLabelText("Render preview");
  expect((fetchMock.mock.calls[0][1]?.body as FormData).get("source")).toBe("https://www.youtube.com/watch?v=EFLcrYJEkpc");
});

test("rejects an app page URL without a valid plan video before uploading audio", async () => {
  const fetchMock = vi.spyOn(global, "fetch");
  render(<ScriptVideoForm />);
  fireEvent.change(screen.getByLabelText("YouTube URL"), { target: { value: window.location.href } });
  fireEvent.change(screen.getByLabelText("Complete narration"), { target: { files: [new File(["audio"], "voice.wav")] } });
  fireEvent.click(screen.getByText("Check materials and duration"));
  expect(await screen.findByRole("alert")).toHaveTextContent("page address is not a video source");
  expect(fetchMock).not.toHaveBeenCalled();
});

test("Claude planning is explicit and rendering uses the reviewed proposal receipt", async () => {
  const request = vi.spyOn(global, "fetch")
    .mockResolvedValueOnce(Response.json({ token: "original", duration: 3, audio_duration: 3, scenes: [], warnings: [], alignment_confidence: {} }))
    .mockResolvedValueOnce(Response.json({ direction: "draft", plan: { scenes: [{ id: "approved" }] } }))
    .mockResolvedValueOnce(Response.json({ task_id: "edited" }));
  render(<ScriptVideoForm styleOwner="demo" />);
  fireEvent.change(screen.getByLabelText("Planning mode"), { target: { value: "claude" } });
  fireEvent.change(screen.getByLabelText("General editing style"), { target: { value: "Slow pacing" } });
  fireEvent.change(screen.getByLabelText("Brief for this video"), { target: { value: "Hold on red" } });
  expect(localStorage.getItem("supoclip:script-video:style:demo")).toBe("Slow pacing");
  fireEvent.change(screen.getByLabelText("YouTube URL"), { target: { value: "https://www.youtube.com/watch?v=abc" } });
  fireEvent.change(screen.getByLabelText("Complete narration"), { target: { files: [new File(["demo"], "voice.wav")] } });
  fireEvent.click(screen.getByText("Check materials and duration"));
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const propose = await screen.findByText("Request Claude proposal");
  fireEvent.click(propose);
  expect(request).toHaveBeenCalledTimes(1);
  fireEvent.click(propose);
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(await screen.findByText("Download edit plan")).toBeInTheDocument();
  expect(screen.getByLabelText("Plan JSON")).toHaveValue(JSON.stringify({ scenes: [{ id: "approved" }] }, null, 2));
  expect(request).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toMatchObject({ share_with_striver: true, general_style: "Slow pacing", brief: "Hold on red" });
  fireEvent.click(screen.getByText("Generate Script-to-Video"));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/tasks/edited"));
  expect(JSON.parse(String(request.mock.calls[2][1]?.body))).toMatchObject({ token: "original", direction: "draft" });
});
