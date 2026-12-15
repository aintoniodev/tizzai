import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CaptureUpdateAction, Excalidraw } from "@excalidraw/excalidraw";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import "@excalidraw/excalidraw/index.css";
import type { PipecatClient } from "@pipecat-ai/client-js";
import { BoardSequence, fromBoard, isBoardOp, isBoardSnapshot, isVoiceDevice, opElements } from "./board";
import { boardLink, deviceId, type LinkState } from "./boardLink";
import { voiceClient } from "./voice";

declare global {
  interface Window {
    // Where server messages enter the board; tests drive and read the board through it.
    __tizzai?: {
      receive: (message: unknown) => void;
      api: ExcalidrawImperativeAPI;
      /** Drops the board connection as a network failure would, for `ms`. */
      dropBoard: (ms: number) => void;
      /** Whether this device's microphone is live. */
      micLive: () => boolean;
    };
  }
}

export function App() {
  const device = useMemo(deviceId, []);
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [status, setStatus] = useState("idle");
  const [linkState, setLinkState] = useState<LinkState>("conectando");
  const [voiceDevice, setVoiceDevice] = useState<string | null | undefined>(undefined); // undefined: not heard yet
  const client = useRef<PipecatClient | null>(null);
  const link = useRef<ReturnType<typeof boardLink> | null>(null);
  const sequence = useRef(new BoardSequence());
  const early = useRef<unknown[]>([]); // messages that came before the board was ready

  const releaseVoice = useCallback(async () => {
    const voice = client.current;
    client.current = null;
    voice?.tracks().local.audio?.stop();
    await voice?.disconnect();
  }, []);

  const receive = useCallback(
    (message: unknown) => {
      if (!api) {
        early.current.push(message);
        return;
      }
      if (isBoardSnapshot(message)) {
        // The server's board replaces ours; what the learner has not sent yet stays.
        const ops = sequence.current.reset(message);
        const unsent = api.getSceneElements().filter((e) => !fromBoard(e));
        api.updateScene({
          elements: [...ops.flatMap(opElements), ...unsent],
          captureUpdate: CaptureUpdateAction.NEVER,
        });
      } else if (isBoardOp(message)) {
        const ops = sequence.current.receive(message);
        if (ops.length === 0) return;
        api.updateScene({
          elements: [...api.getSceneElements(), ...ops.flatMap(opElements)],
          // Tutor shapes are not the learner's to undo.
          captureUpdate: CaptureUpdateAction.NEVER,
        });
      } else if (isVoiceDevice(message)) {
        setVoiceDevice(message.device);
        // The voice moved to another device: let go of the microphone and speaker.
        if (message.device !== device && client.current) void releaseVoice();
      }
    },
    [api, device, releaseVoice],
  );

  const receiveRef = useRef(receive);
  receiveRef.current = receive;

  useEffect(() => {
    const board = boardLink({
      device,
      onMessage: (message) => receiveRef.current(message),
      onState: setLinkState,
    });
    link.current = board;
    return () => board.close();
  }, [device]);

  useEffect(() => {
    if (!api) return;
    for (const message of early.current.splice(0)) receive(message);
    window.__tizzai = {
      receive,
      api,
      dropBoard: (ms) => link.current?.drop(ms),
      micLive: () => client.current?.tracks().local.audio?.readyState === "live",
    };
  }, [api, receive]);

  const takeVoice = async () => {
    // Starting from a click lets the browser play the tutor's voice.
    client.current = voiceClient({ device, onServerMessage: receive, onStatus: setStatus });
    setStatus("connecting");
    try {
      await client.current.connect();
    } catch (error) {
      setStatus(`error: ${String(error)}`);
    }
  };

  const voice =
    voiceDevice === undefined
      ? ""
      : voiceDevice === device
        ? "Tienes la voz"
        : voiceDevice
          ? "La voz está en otro dispositivo"
          : "Nadie tiene la voz";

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
      <div
        style={{
          position: "absolute",
          right: 72,
          bottom: 16,
          zIndex: 10,
          display: "flex",
          gap: 8,
          alignItems: "center",
          fontFamily: "system-ui",
        }}
      >
        <span>
          Pizarra <span data-testid="board">{linkState}</span>
        </span>
        <span data-testid="voice">{voice}</span>
        <span data-testid="status">{status}</span>
        {voiceDevice === device ? (
          <button onClick={releaseVoice}>Terminar</button>
        ) : voiceDevice ? (
          <button onClick={takeVoice} data-testid="take-voice">
            Usar este dispositivo para la voz
          </button>
        ) : (
          <button onClick={takeVoice} data-testid="start">
            Empezar la lección
          </button>
        )}
      </div>
      <audio id="tutor-voice" autoPlay />
    </div>
  );
}
