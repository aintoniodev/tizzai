# Tizzai

A tutor that teaches a topic by talking and drawing on a shared board at once, and that the learner can interrupt, question and annotate at any moment.

## Lessons

**Lesson** (lección):
A prepared explanation of one topic: its narrative thread, cut into segments, written before any session gives it.
_Avoid_: course, script, class

**Narrative thread** (hilo argumental):
The order in which a lesson's segments build on one another, so each idea follows from the one before.
_Avoid_: outline, flow

**Segment** (segmento):
One idea of a lesson: what the tutor says, what it draws while saying it, and the check question that closes it.
_Avoid_: step, slide, chunk

**Check question** (pregunta de repaso):
The question that closes a segment and asks the learner to explain its idea in their own words.
_Avoid_: quiz, test

**Hint** (pista):
What the tutor gives in place of the answer when the learner misses a check question.

**Private lesson** (lección privada):
A lesson kept out of the public repository because it carries a third party's internal data or text derived from a copyrighted work.

## Sessions

**Session** (sesión):
One sitting in which the tutor gives a lesson to a learner, with every interruption, question and annotation it held.

**Tutor**:
The live agent that speaks, draws and listens during a session.
_Avoid_: bot, assistant, Jarvis

**Learner** (aprendiz):
The person a session teaches.
_Avoid_: user, student

**Interruption** (interrupción):
The learner starting to speak while the tutor speaks; the tutor goes quiet and the board freezes until it answers.
_Avoid_: barge-in (in prose for the learner)

**Voice device** (dispositivo de voz):
The device of a session that carries the microphone and the speaker; any connected device can be it.

**Quality bar** (vara):
The seven conditions every session is measured against: narrative thread, sync, interruption, answer, segments, annotations and cost.

**Label** (etiqueta):
The owner's verdict on a session after reviewing it: pass, or fail with the quality-bar item that went wrong first and a note on what happened.
_Avoid_: rating, grade

## Board

**Board** (pizarra):
The one canvas a session shows on every connected device, which the tutor and the learner both draw on.
_Avoid_: whiteboard, canvas (in prose for the learner)

**Stroke** (trazo):
A mark the tutor draws, shown while it is being drawn rather than appearing whole.

**Signal** (señal):
A mark that points at what the tutor is talking about now, such as a circle, an underline or the pointer, gone once the talk moves on.
_Avoid_: highlight

**Annotation** (anotación):
A mark the learner makes on the board.

**Cut** (corte):
The single protocol event that stops the tutor's output and freezes the board for an interruption or a pause.

**Voice lease** (alquiler de voz):
The session's grant of the microphone and speaker to one device at a time, fenced by an epoch.

## Protocol

**Live session protocol** (protocolo de sesión viva):
The rules by which a session's devices identify themselves, receive causal board and voice events, and share one presentation clock.

**Capability** (capacidad):
A scoped permission a paired device holds: view the board, annotate it, control the lesson, or carry the voice.

**Journal** (diario):
A session's append-only causal history: its trace, with one sequence number per event.
