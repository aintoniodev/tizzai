# The voice can ride a WebSocket

The voice goes over WebRTC: SmallWebRTC sends the audio over UDP, straight between the device and the server. Some browsers reach the server only through a TCP proxy, with no route for UDP. One example is a browser built into a tool on another machine, which reaches the server's `localhost` that way. There the board works, since it is HTTP and a WebSocket, but WebRTC's ICE never connects and the voice sticks at "connecting". We will not ask the learner to set up Tailscale or open firewall ports for it.

So the voice can also ride a plain WebSocket at `/api/voice`, on the board's own origin. It goes through Vite's `/api` proxy like everything else, so it reaches the server wherever the board does. The server runs the same voice bot on Pipecat's FastAPI WebSocket transport instead of SmallWebRTC, with the same session pipeline. The audio is raw PCM in Pipecat's protobuf frames: 16 kHz from the microphone and 24 kHz from the tutor, the rates Gemini Live uses. The browser still takes the microphone with `getUserMedia` and plays the tutor's voice itself. The same rules hold as on `/api/offer`. Only a paired device with the `voice` capability may connect. Connecting takes the voice lease with a new epoch. A lesson switch, a revocation or another device taking the voice hangs it up. The journal records the same events.

The board picks the transport: `?voice=webrtc`, `?voice=ws` or `?voice=auto` on its URL, or else `VITE_TIZZAI_VOICE` when Vite starts. The default is `auto`, which tries WebRTC first and moves to the WebSocket if WebRTC has not connected within 5 seconds or its offer fails. This is safe with the lease, because only this device is involved: the WebSocket takes the lease again with a newer epoch, and that hangs up the WebRTC pipeline that never got its media.

## Considered Options

- **Tailscale, or a TURN server over TCP:** both keep WebRTC, but each is one more thing to install and run, and the learner does not want either.
- **Only a setting, with no fallback:** simpler, but the learner would have to know which network they are on. The fallback costs one timer and one more connection.
- **WebSocket by default:** it works everywhere the board works, but it gives up WebRTC's jitter buffer and lower latency on the networks where WebRTC works fine.

## Consequences

- Over TCP, one lost packet holds up every packet behind it until it is resent (head-of-line blocking). On a lossy network the tutor's voice stutters or arrives late, where WebRTC would drop the packet and go on. Audio from the proxy hop and its buffering arrives a little later as well. On a local link this is tens of milliseconds.
- In `auto`, a network that blocks UDP takes 5 seconds longer to start the voice. A device that knows its network can skip that with `?voice=ws`.
- The WebSocket voice authenticates with the device cookie alone, as `/api/offer` does: unlike `/api/live`, it has no signed challenge and checks no origin. The cookie is `SameSite=Lax`, which keeps other sites from using it, but not another page served from the same host.
