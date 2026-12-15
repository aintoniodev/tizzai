// The lessons the session server can give (server/tizzai/bot.py, GET /api/lessons),
// and the choice of one (server/tizzai/host.py, POST /api/session).
// A lesson with problems is listed so its author sees why, but it cannot be started.

export interface LessonEntry {
  id: string;
  title: string;
  private: boolean;
  problems: string[];
}

export async function fetchLessons(): Promise<LessonEntry[]> {
  const response = await fetch("/api/lessons");
  if (!response.ok) throw new Error(`GET /api/lessons: ${response.status}`);
  return (await response.json()) as LessonEntry[];
}

/**
 * Asks the session server to give a lesson (POST /api/session); returns why it
 * cannot, or nothing when the session gives it.
 */
export async function startLesson(lesson: string): Promise<string[]> {
  const response = await fetch("/api/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lesson }),
  });
  if (response.status === 422) return ((await response.json()) as { problems: string[] }).problems;
  if (!response.ok) throw new Error(`POST /api/session: ${response.status}`);
  return [];
}

export function lessonLabel(lesson: LessonEntry): string {
  if (lesson.problems.length) return `${lesson.title} (no se puede dar: ${lesson.problems.join("; ")})`;
  return lesson.private ? `${lesson.title} (privada)` : lesson.title;
}
