// Every device's link to the board on the session server: a WebSocket that reconnects
// on its own. On each (re)connect the server sends a snapshot, then live messages.
// The device sends the learner's marks the other way (see marks.ts).

export type LinkState = "conectando" | "conectada" | "desconectada";

const RETRY_MS = 1_000;

export function boardLink(handlers: {
  device: string;
  onMessage: (message: unknown) => void;
  onState: (state: LinkState) => void;
}) {
  let socket: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let closed = false;

  const url = () => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${location.host}/api/board?device=${encodeURIComponent(handlers.device)}`;
  };

  const reconnectIn = (ms: number) => {
    clearTimeout(retry);
    retry = setTimeout(open, ms);
  };

  function open() {
    if (closed) return;
    handlers.onState("conectando");
    const ws = new WebSocket(url());
    socket = ws;
    ws.onopen = () => handlers.onState("conectada");
    ws.onmessage = (event) => handlers.onMessage(JSON.parse(event.data as string));
    ws.onclose = () => {
      if (socket !== ws) return; // a dropped socket, already replaced or retrying
      socket = null;
      handlers.onState("desconectada");
      reconnectIn(RETRY_MS);
    };
  }

  open();

  return {
    /** Sends a message to the server; dropped while the link is down (the next snapshot catches up). */
    send(message: unknown) {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
    },
    /** Drops the connection as a network failure would, and stays away for `ms`. */
    drop(ms: number) {
      const ws = socket;
      socket = null;
      ws?.close();
      handlers.onState("desconectada");
      reconnectIn(ms);
    },
    close() {
      closed = true;
      clearTimeout(retry);
      const ws = socket;
      socket = null;
      ws?.close();
    },
  };
}

/** This device's id for the session: kept across reloads of the same tab. */
export function deviceId(): string {
  const key = "tizzai-device";
  let id = sessionStorage.getItem(key);
  if (!id) {
    id = Math.random().toString(36).slice(2, 10);
    sessionStorage.setItem(key, id);
  }
  return id;
}
