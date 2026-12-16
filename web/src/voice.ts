// The voice device: microphone and speaker through Pipecat's client over SmallWebRTC.
// On the laptop (localhost) the browser allows the microphone without HTTPS; other
// devices need the board over HTTPS (Tailscale, see the README).
// Connecting takes the voice lease for this device: the server stops the previous
// device's pipeline and broadcasts the new holder over the live link.

import { PipecatClient } from "@pipecat-ai/client-js";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";

export function voiceClient(handlers: {
  device: string;
  onServerMessage: (data: unknown) => void;
  onStatus: (status: string) => void;
}) {
  const client = new PipecatClient({
    transport: new SmallWebRTCTransport({ webrtcRequestParams: { endpoint: `/api/offer?session_id=${encodeURIComponent(handlers.device)}` } }),
    enableMic: true,
    enableCam: false,
    callbacks: {
      onServerMessage: handlers.onServerMessage,
      onTransportStateChanged: (state) => handlers.onStatus(state),
      onBotReady: () => handlers.onStatus("ready"),
      onDisconnected: () => handlers.onStatus("disconnected"),
      onTrackStarted: (track, participant) => {
        // Play the tutor's voice.
        if (track.kind !== "audio" || participant?.local) return;
        const audio = document.getElementById("tutor-voice") as HTMLAudioElement;
        audio.srcObject = new MediaStream([track]);
        void audio.play();
      },
    },
  });
  return client;
}
