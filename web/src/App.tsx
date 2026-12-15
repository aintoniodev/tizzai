import { useCallback, useEffect, useRef, useState } from "react";
import { CaptureUpdateAction, Excalidraw } from "@excalidraw/excalidraw";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import "@excalidraw/excalidraw/index.css";
import type { PipecatClient } from "@pipecat-ai/client-js";
import {
  arrowElements,
  type BoardOp,
  crossOutElements,
  isBoardOp,
  shapeElements,
  signalElements,
} from "./board";
import { fetchLessons, type LessonEntry, lessonLabel } from "./lessons";
import { StrokeLayer } from "./strokeLayer";
import { voiceClient } from "./voice";

declare global {
  interface Window {
    // Where server messages enter the board; tests drive the board through it.
    __tizzai?: {
      receive: (message: unknown) => void;
      api: ExcalidrawImperativeAPI;
      // True once every board operation received so far has been drawn.
      idle: () => boolean;
    };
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
  const svg = useRef<SVGSVGElement>(null);
  const layer = useRef<StrokeLayer | null>(null);
  // Board operations are drawn one after another, in sequence order.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const queued = useRef(0);

  const apply = useCallback(
    (op: BoardOp) => {
      if (!api || !layer.current) {
        pending.current.push(op);
        return;
      }
      if (op.seq <= lastSeq.current) return; // already applied
      lastSeq.current = op.seq;
      const strokes = layer.current;
      queued.current += 1;
      queue.current = queue.current
        .then(() => draw(api, strokes, op))
        .catch((error) => console.error("board operation failed", op, error))
        .finally(() => {
          queued.current -= 1;
        });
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
    if (!api || !svg.current) return;
    const strokes = new StrokeLayer(api, svg.current);
    layer.current = strokes;
    const follow = () => strokes.followView();
    const unsubscribe = [api.onScrollChange(follow), api.onChange(follow)];
    window.addEventListener("resize", follow);
    for (const op of pending.current.splice(0)) apply(op);
    window.__tizzai = { receive, api, idle: () => queued.current === 0 };
    return () => {
      unsubscribe.forEach((u) => u());
      window.removeEventListener("resize", follow);
    };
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
      <svg
        ref={svg}
        data-testid="stroke-layer"
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none", zIndex: 2 }}
      />
      <audio id="tutor-voice" autoPlay />
    </div>
  );
}

/** Apply one board operation: draw it on the stroke layer and commit it to the board. */
async function draw(api: ExcalidrawImperativeAPI, strokes: StrokeLayer, op: BoardOp) {
  const onBoard = (id: string) => api.getSceneElements().find((e) => e.id === id);
  switch (op.op) {
    case "add-shape": {
      const elements = shapeElements(op.shape);
      await bringIntoView(api, elements);
      await strokes.draw(op.shape.id, elements);
      return;
    }
    case "connect": {
      const from = onBoard(op.arrow.from);
      const to = onBoard(op.arrow.to);
      if (!from || !to) return;
      const { elements, shapes } = arrowElements(op.arrow, from, to);
      await bringIntoView(api, elements);
      await strokes.draw(op.arrow.id, elements, shapes);
      return;
    }
    case "cross-out": {
      const shape = onBoard(op.shape_id);
      if (!shape) return;
      await bringIntoView(api, [shape]);
      await strokes.draw(`cross:${op.shape_id}`, crossOutElements(op.shape_id, shape));
      return;
    }
    case "signal": {
      const shape = onBoard(op.shape_id);
      if (!shape) return;
      const elements = signalElements(op.shape_id, op.mark, shape);
      await bringIntoView(api, [shape, ...elements]);
      await strokes.signal(op.shape_id, op.mark, elements);
      return;
    }
    case "clear-signal":
      strokes.clearSignal();
      return;
    case "move-view": {
      const shape = onBoard(op.shape_id);
      if (shape) await moveView(api, [shape]);
      return;
    }
  }
}

const MOVE_MS = 300;

/** When the drawing outgrows the screen, move the view to where the next stroke goes. */
async function bringIntoView(api: ExcalidrawImperativeAPI, elements: readonly ExcalidrawElement[]) {
  const { scrollX, scrollY, zoom, width, height } = api.getAppState();
  const view = { left: -scrollX, top: -scrollY, right: -scrollX + width / zoom.value, bottom: -scrollY + height / zoom.value };
  const inside = elements.every(
    (e) => e.x >= view.left && e.y >= view.top && e.x + e.width <= view.right && e.y + e.height <= view.bottom,
  );
  if (!inside) await moveView(api, elements);
}

async function moveView(api: ExcalidrawImperativeAPI, elements: readonly ExcalidrawElement[]) {
  api.scrollToContent([...elements], { animate: true, duration: MOVE_MS });
  await new Promise((done) => setTimeout(done, MOVE_MS + 50));
}
