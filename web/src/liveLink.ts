// This device's live protocol link: one WebSocket to /api/live, authenticated
// with a fresh challenge signed by the device key on every connect. It keeps the
// shared clock in sync, forwards live board/session messages to the app, and
// resolves start-lesson requests from their start-result messages.

import { ClockSync, type ClockPong } from "./clock";
import { me, signNonce } from "./identity";

export type LinkState = "conectando" | "conectada" | "desconectada";

export interface AttachedMessage {
  type: "attached";
  device: string;
  owner: string;
  capabilities: string[];
  session: string | null;
  cursor: number;
  clock: number;
  voice_epoch: number;
}

export function isAttached(message: unknown): message is AttachedMessage {
  return (
    typeof message === "object" &&
    message !== null &&
    (message as { type?: unknown }).type === "attached" &&
    typeof (message as { device?: unknown }).device === "string"
  );
}

export type StartResult =
  | { started: true }
  | { started: false; running: string }
  | { started: false; problems: string[] };

export interface LiveHandlers {
  onMessage: (message: unknown) => void;
  onState: (state: LinkState) => void;
  onUnauthorized: () => void;
}

interface PendingStart {
  resolve: (result: StartResult) => void;
  reject: (error: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

const RETRY_MS = 1_000;
const PING_EVERY_MS = 10_000;
const START_TIMEOUT_MS = 15_000;

export function liveLink(handlers: LiveHandlers) {
  const clock = new ClockSync();
  let socket: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let pingTimer: ReturnType<typeof setInterval> | undefined;
  let pingId = 0;
  let requestId = 0;
  let closed = false;
  let halted = false;
  let authenticated = false;
  let attachedInfo: AttachedMessage | null = null;
  const pendingStarts = new Map<string, PendingStart>();

  const url = () => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${location.host}/api/live`;
  };

  const clearRetry = () => {
    if (retry !== undefined) {
      clearTimeout(retry);
      retry = undefined;
    }
  };

  const stopPings = () => {
    if (pingTimer !== undefined) {
      clearInterval(pingTimer);
      pingTimer = undefined;
    }
  };

  const rejectPending = (reason: string) => {
    for (const [id, pending] of [...pendingStarts]) {
      clearTimeout(pending.timer);
      pendingStarts.delete(id);
      pending.reject(new Error(reason));
    }
  };

  const sendRaw = (message: unknown): boolean => {
    if (socket?.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify(message));
      return true;
    } catch {
      return false;
    }
  };

  const sendPing = () => {
    if (!authenticated || socket?.readyState !== WebSocket.OPEN) return;
    const id = (pingId += 1);
    sendRaw({ type: "clock-ping", id, t0: clock.clientNow() });
  };

  const startPings = () => {
    stopPings();
    // An initial burst settles the offset before the first scheduled operations.
    sendPing();
    sendPing();
    sendPing();
    pingTimer = setInterval(sendPing, PING_EVERY_MS);
  };

  const unauthorized = () => {
    if (halted) return;
    halted = true;
    authenticated = false;
    attachedInfo = null;
    clearRetry();
    stopPings();
    rejectPending("live link unauthorized");
    handlers.onState("desconectada");
    handlers.onUnauthorized();
  };

  const reconnectIn = (ms: number) => {
    if (closed || halted) return;
    clearRetry();
    retry = setTimeout(() => {
      retry = undefined;
      open();
    }, ms);
  };

  const resolveStart = (message: Record<string, unknown>) => {
    const id = message.request_id;
    if (typeof id !== "string") return;
    const pending = pendingStarts.get(id);
    if (!pending) return;
    pendingStarts.delete(id);
    clearTimeout(pending.timer);
    if (message.ok === true) {
      pending.resolve({ started: true });
    } else if (typeof message.running === "string") {
      pending.resolve({ started: false, running: message.running });
    } else if (Array.isArray(message.problems)) {
      pending.resolve({ started: false, problems: message.problems.map(String) });
    } else {
      pending.reject(new Error(typeof message.error === "string" ? message.error : "invalid start-result"));
    }
  };

  const handleMessage = (ws: WebSocket, message: Record<string, unknown>) => {
    switch (message.type) {
      case "challenge": {
        const nonce = message.nonce;
        if (typeof nonce !== "string") return;
        void signNonce(nonce)
          .then((signature) => {
            if (socket !== ws || ws.readyState !== WebSocket.OPEN || closed || halted) return;
            ws.send(JSON.stringify({ type: "authenticate", signature }));
          })
          .catch((error) => {
            console.error("no pude firmar el reto del servidor", error);
            if (socket === ws) ws.close();
          });
        return;
      }
      case "clock-pong":
        clock.onPong(message as unknown as ClockPong);
        return;
      case "attached":
        if (!isAttached(message)) return;
        attachedInfo = message;
        // Seed the offset from attached.clock until the first clock-pong refines it.
        if (Number.isFinite(message.clock)) clock.offset = message.clock - clock.clientNow();
        authenticated = true;
        handlers.onState("conectada");
        startPings();
        handlers.onMessage(message);
        return;
      case "start-result":
        resolveStart(message);
        return;
      default:
        handlers.onMessage(message);
    }
  };

  function open() {
    if (closed || halted) return;
    handlers.onState("conectando");
    let ws: WebSocket;
    try {
      ws = new WebSocket(url());
    } catch {
      handlers.onState("desconectada");
      reconnectIn(RETRY_MS);
      return;
    }
    socket = ws;

    ws.onopen = () => {
      // The server sends the challenge; authentication finishes at `attached`.
    };

    ws.onmessage = (event) => {
      if (socket !== ws) return;
      let message: unknown;
      try {
        message = JSON.parse(String(event.data));
      } catch {
        return;
      }
      if (typeof message !== "object" || message === null) return;
      handleMessage(ws, message as Record<string, unknown>);
    };

    ws.onclose = (event) => {
      if (socket !== ws) return;
      const wasAttached = authenticated;
      socket = null;
      authenticated = false;
      attachedInfo = null;
      stopPings();
      rejectPending("live link disconnected");
      if (closed || halted) return;
      if (event.code === 4401 || event.code === 4403) {
        unauthorized();
        return;
      }
      handlers.onState("desconectada");
      if (!wasAttached) {
        // A rejected handshake can surface as a generic close; check whether the
        // device cookie still names a paired device before retrying.
        void me()
          .then((device) => {
            if (closed || halted) return;
            if (device === null) unauthorized();
            else reconnectIn(RETRY_MS);
          })
          .catch(() => {
            if (closed || halted) return;
            reconnectIn(RETRY_MS);
          });
        return;
      }
      reconnectIn(RETRY_MS);
    };
  }

  const send = (message: unknown): boolean => {
    if (!authenticated) return false;
    return sendRaw(message);
  };

  const startLesson = (lesson: string, confirm = false): Promise<StartResult> => {
    if (!authenticated || socket?.readyState !== WebSocket.OPEN) {
      return Promise.reject(new Error("el enlace con el servidor no está conectado"));
    }
    const id = `start-${Date.now()}-${(requestId += 1)}`;
    return new Promise<StartResult>((resolve, reject) => {
      const timer = setTimeout(() => {
        pendingStarts.delete(id);
        reject(new Error("el servidor no respondió a la lección"));
      }, START_TIMEOUT_MS);
      pendingStarts.set(id, { resolve, reject, timer });
      if (!sendRaw({ type: "start-lesson", request_id: id, lesson, confirm })) {
        clearTimeout(timer);
        pendingStarts.delete(id);
        reject(new Error("el enlace con el servidor no está conectado"));
      }
    });
  };

  const drop = (ms: number) => {
    clearRetry();
    const ws = socket;
    socket = null;
    authenticated = false;
    attachedInfo = null;
    stopPings();
    rejectPending("live link dropped");
    ws?.close();
    handlers.onState("desconectada");
    if (closed || halted) return;
    reconnectIn(ms);
  };

  const close = () => {
    if (closed) return;
    closed = true;
    clearRetry();
    stopPings();
    authenticated = false;
    attachedInfo = null;
    rejectPending("live link closed");
    const ws = socket;
    socket = null;
    ws?.close();
  };

  open();

  return {
    clock,
    get deviceId(): string | null {
      return attachedInfo?.device ?? null;
    },
    /** The attached device record once authenticated, or null before attach. */
    get pairedDevice(): AttachedMessage | null {
      return attachedInfo;
    },
    serverTime: () => clock.now(),
    send,
    startLesson,
    sendPing,
    drop,
    close,
  };
}

export type LiveLink = ReturnType<typeof liveLink>;
