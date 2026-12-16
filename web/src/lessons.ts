// The lessons the session server can list (server/tizzai/bot.py, GET /api/lessons)
// and the human label for a lesson in the picker. Starting a lesson goes through
// the live protocol link (liveLink.ts, start-lesson/start-result).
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

export function lessonLabel(lesson: LessonEntry): string {
  if (lesson.problems.length) return `${lesson.title} (no se puede dar: ${lesson.problems.join("; ")})`;
  return lesson.private ? `${lesson.title} (privada)` : lesson.title;
}
