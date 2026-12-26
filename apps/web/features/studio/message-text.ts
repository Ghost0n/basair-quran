import type { ResearchAgentResponse } from "@q-basair/shared";

/**
 * Marks what the study assistant writes itself as coming from the app (shown
 * on every answer and kept on a copied one), apart from the ayahs it quotes.
 */
export const APP_ANSWER_LABEL = "كتبه مساعد بصائر — مستند على القرآن وحدَه";

/**
 * An answer as copied from the chat: its text, then each ayah it rests on,
 * quoted with its reference — the same evidence the thread shows — then the
 * line saying who wrote the answer (`attribution`, when given).
 */
export function answerAsText(
  response: ResearchAgentResponse | undefined,
  fallback: string,
  reference: (ayah: ResearchAgentResponse["ayahs"][number]) => string,
  attribution?: string,
): string {
  const parts: string[] = [];
  const legacy = response?.tafssir
    ? Object.values(response.tafssir).filter((value): value is string => typeof value === "string" && value.trim().length > 0)
    : [];
  const body = legacy.length ? legacy.join("\n\n") : (response?.answer ?? fallback);
  if (body.trim()) parts.push(body.trim());
  const ayahs = response?.ayahs ?? [];
  if (ayahs.length) parts.push(ayahs.map((ayah) => `﴿${ayah.text.trim()}﴾ [${reference(ayah)}]`).join("\n"));
  if (attribution?.trim() && parts.length) parts.push(`— ${attribution.trim()}`);
  return parts.join("\n\n");
}
