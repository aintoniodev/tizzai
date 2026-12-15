import { useCallback, useEffect, useRef, useState } from "react";
import { CaptureUpdateAction, Excalidraw } from "@excalidraw/excalidraw";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import "@excalidraw/excalidraw/index.css";
import type { PipecatClient } from "@pipecat-ai/client-js";
import { type BoardOp, isBoardOp, shapeElements } from "./board";
import { fetchLessons, type LessonEntry, lessonLabel } from "./lessons";
import { voiceClient } from "./voice";

declare global {
  interface Window {
    // Where server messages enter the board; tests drive the board through it.
    __tizzai?: { receive: (message: unknown) => void; api: ExcalidrawImperativeAPI };
  }
}

export function App() {
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [status, setStatus] = useState("idle");
  const [lessons, setLessons] = useState<LessonEntry[]>([]);
  const [lesson, setLesson] = useState("");
  const client = useRef<PipecatClient | null>(null);
  const pending = useRef<BoardOp[]>([]);
  const lastSeq = useRef(0);

  const apply = useCallback(
    (op: BoardOp) => {
      if (!api) {
        pending.current.push(op);
        return;
      }
      if (op.seq <= lastSeq.current) return; // already applied
      lastSeq.current = op.seq;
      if (op.op === "add-shape") {
        api.updateScene({
          elements: [...api.getSceneElements(), ...shapeElements(op.shape)],
          // Tutor shapes are not the learner's to undo.
          captureUpdate: CaptureUpdateAction.NEVER,
        });
      } else if (op.op === "fit-board") {
        api.scrollToContent(api.getSceneElements(), {
          fitToViewport: true,
          viewportZoomFactor: 0.9, // a margin around the board
          animate: true,
        });
      }
    },
    [api],
  );

  const receive = useCallback(
    (message: unknown) => {
      if (isBoardOp(message)) apply(message);
    },
    [apply],
  );

  useEffect(() => {
    if (!api) return;
    for (const op of pending.current.splice(0)) apply(op);
    window.__tizzai = { receive, api };
  }, [api, apply, receive]);

  useEffect(() => {
    fetchLessons()
      .then((listed) => {
        setLessons(listed);
        setLesson(listed.find((l) => l.problems.length === 0)?.id ?? "");
      })
      .catch(() => setStatus("error: no puedo listar las lecciones"));
  }, []);

  const start = async () => {
    // Starting from a click lets the browser play the tutor's voice.
    client.current = voiceClient(lesson, { onServerMessage: receive, onStatus: setStatus });
    setStatus("connecting");
    try {
      await client.current.connect();
    } catch (error) {
      setStatus(`error: ${String(error)}`);
    }
  };

  const stop = async () => {
    await client.current?.disconnect();
    client.current = null;
  };

  const live = status !== "idle" && status !== "disconnected" && !status.startsWith("error");

  return (
    <div style={{ height: "100%", position: "relative" }}>
      <Excalidraw
        excalidrawAPI={setApi}
        initialData={{ appState: { viewBackgroundColor: "#ffffff" } }}
        theme="light"
        UIOptions={{
          canvasActions: { loadScene: false, saveToActiveFile: false, export: false, saveAsImage: false },
        }}
      />
      <div style={{ position: "absolute", right: 72, bottom: 16, zIndex: 10, display: "flex", gap: 8, alignItems: "center", fontFamily: "system-ui" }}>
        <span data-testid="status">{status}</span>
        <label>
          Lección{" "}
          <select value={lesson} onChange={(e) => setLesson(e.target.value)} disabled={live}>
            {lessons.map((l) => (
              <option key={`${l.private}-${l.id}`} value={l.id} disabled={l.problems.length > 0}>
                {lessonLabel(l)}
              </option>
            ))}
          </select>
        </label>
        {live ? (
          <button onClick={stop}>Terminar</button>
        ) : (
          <button onClick={start} data-testid="start" disabled={!lesson}>
            Empezar la lección
          </button>
        )}
      </div>
      <audio id="tutor-voice" autoPlay />
    </div>
  );
}
