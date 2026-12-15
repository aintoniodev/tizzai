// The voice device: microphone and speaker through Pipecat's client over SmallWebRTC.
// On the laptop (localhost) the browser allows the microphone without HTTPS.

import { PipecatClient } from "@pipecat-ai/client-js";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";

export function voiceClient(handlers: {
  onServerMessage: (data: unknown) => void;
  onStatus: (status: string) => void;
}) {
  const client = new PipecatClient({
    transport: new SmallWebRTCTransport({ webrtcRequestParams: { endpoint: "/api/offer" } }),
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
