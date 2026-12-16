// The voice device: microphone and speaker through Pipecat's client.
// On the laptop (localhost) the browser allows the microphone without HTTPS; other
// devices need the board over HTTPS (Tailscale, see the README).
// Connecting takes the voice lease for this device: the server stops the previous
// device's pipeline and broadcasts the new holder over the live link.
//
// Two transports (ADR-0007): SmallWebRTC (/api/offer, audio over UDP) and Pipecat's
// WebSocket transport (/api/voice, audio as PCM over TCP on the board's own origin),
// for a browser that reaches the server only through a TCP proxy. Which one comes
// from `?voice=webrtc|ws|auto` on the board's URL, else VITE_TIZZAI_VOICE, else
// "auto": WebRTC first, and the WebSocket if WebRTC has not connected in a few seconds.

import { PipecatClient, type TransportState } from "@pipecat-ai/client-js";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";
import { ProtobufFrameSerializer, WavMediaManager, WebSocketTransport } from "@pipecat-ai/websocket-transport";

export type VoiceMode = "webrtc" | "ws" | "auto";
export type VoiceTransport = "webrtc" | "websocket";

// What Gemini Live hears and says; the server's WebSocket voice uses the same rates.
const MIC_SAMPLE_RATE = 16000;
const MIC_CHUNK_SAMPLES = 512;
/** How long "auto" gives WebRTC to connect before it moves to the WebSocket. */
export const WEBRTC_FALLBACK_MS = 5000;

const MODES: readonly VoiceMode[] = ["webrtc", "ws", "auto"];

/** The voice transport this board asks for: the URL's `?voice=`, else the build's default. */
export function voiceMode(): VoiceMode {
  const asked = new URLSearchParams(location.search).get("voice") ?? import.meta.env.VITE_TIZZAI_VOICE;
  return MODES.find((mode) => mode === asked) ?? "auto";
}

/** Samples of the tutor's voice this page received over the WebSocket, for the tests. */
let tutorSamples = 0;
export const tutorAudio = () => tutorSamples;

// The WebSocket transport plays the tutor's PCM itself (an AudioWorklet), and takes
// the microphone with getUserMedia. Counting what it plays shows the voice came.
// Its declaration comes from @pipecat-ai/transport-lib, bundled without its types, so
// the constructor's (recorderChunkSize, recorderSampleRate) is spelled out here.
const MediaManager = WavMediaManager as unknown as new (
  recorderChunkSize: number,
  recorderSampleRate: number,
) => { bufferBotAudio(data: ArrayBuffer | Int16Array, id?: string): unknown };

class TutorVoice extends MediaManager {
  bufferBotAudio(data: ArrayBuffer | Int16Array, id?: string) {
    tutorSamples += data instanceof Int16Array ? data.length : data.byteLength / 2;
    return super.bufferBotAudio(data, id);
  }
}

type Handlers = {
  device: string;
  onServerMessage: (data: unknown) => void;
  onStatus: (status: string) => void;
};

function client(transport: VoiceTransport, handlers: Handlers, onState?: (state: TransportState) => void) {
  const device = encodeURIComponent(handlers.device);
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return new PipecatClient({
    transport:
      transport === "webrtc"
        ? new SmallWebRTCTransport({ webrtcRequestParams: { endpoint: `/api/offer?session_id=${device}` } })
        : new WebSocketTransport({
            // Same origin as the board: through Vite's proxy, cookie included.
            wsUrl: `${scheme}://${location.host}/api/voice?session_id=${device}`,
            serializer: new ProtobufFrameSerializer(),
            mediaManager: new TutorVoice(MIC_CHUNK_SAMPLES, MIC_SAMPLE_RATE) as unknown as WavMediaManager,
            recorderSampleRate: MIC_SAMPLE_RATE,
          }),
    enableMic: true,
    enableCam: false,
    callbacks: {
      onServerMessage: handlers.onServerMessage,
      onTransportStateChanged: (state) => {
        onState?.(state);
        handlers.onStatus(state);
      },
      onBotReady: () => handlers.onStatus("ready"),
      onDisconnected: () => handlers.onStatus("disconnected"),
      onTrackStarted: (track, participant) => {
        // Play the tutor's voice when it comes as a track (WebRTC).
        if (track.kind !== "audio" || participant?.local) return;
        const audio = document.getElementById("tutor-voice") as HTMLAudioElement;
        audio.srcObject = new MediaStream([track]);
        void audio.play();
      },
    },
  });
}

/** One voice connection, over the transport the mode picks; `connect` may move it to the WebSocket. */
export class Voice {
  private current: PipecatClient;
  private state: TransportState = "disconnected";
  private stopped = false;
  transport: VoiceTransport;

  constructor(
    private readonly handlers: Handlers,
    private readonly mode: VoiceMode = voiceMode(),
  ) {
    this.transport = mode === "ws" ? "websocket" : "webrtc";
    this.current = client(this.transport, handlers, (state) => (this.state = state));
  }

  async connect(): Promise<void> {
    if (this.mode !== "auto") return void (await this.current.connect());
    // WebRTC first. Its offer takes the voice lease; if its media never flows (UDP
    // blocked), the WebSocket takes the lease again with a newer epoch, which hangs
    // up the WebRTC pipeline on the server. Only this device is involved.
    const webrtc = this.current;
    const connected = await Promise.race([
      webrtc.connect().then(
        () => true,
        () => false,
      ),
      new Promise<boolean>((resolve) => setTimeout(() => resolve(false), WEBRTC_FALLBACK_MS)),
    ]);
    if (connected || this.state === "connected" || this.state === "ready" || this.stopped) return;
    console.warn("WebRTC voice did not connect; moving the voice to the WebSocket");
    await webrtc.disconnect().catch(() => undefined);
    if (this.stopped) return;
    this.transport = "websocket";
    this.current = client("websocket", this.handlers, (state) => (this.state = state));
    await this.current.connect();
  }

  tracks() {
    return this.current.tracks();
  }

  async disconnect(): Promise<void> {
    this.stopped = true;
    await this.current.disconnect();
  }
}

export function voiceClient(handlers: Handlers) {
  return new Voice(handlers);
}
