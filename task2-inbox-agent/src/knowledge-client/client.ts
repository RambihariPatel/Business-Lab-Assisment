import { KnowledgeQueryResponse, KnowledgeQueryResponseSchema } from "../types.js";

export type KnowledgeClientResult =
  | { available: true; data: KnowledgeQueryResponse }
  | { available: false; error: string; statusCode?: number };

export interface KnowledgeBrainClientOptions {
  baseUrl: string;
  apiKey: string;
  timeoutMs?: number;
  maxRetries?: number;
}

/**
 * Typed HTTP client consuming Task 1 (Knowledge Brain API).
 * Task 2 never duplicates Task 1's retrieval or storage logic.
 */
export class KnowledgeBrainClient {
  private readonly baseUrl: string;
  private readonly apiKey: string;
  private readonly timeoutMs: number;
  private readonly maxRetries: number;

  constructor(opts: KnowledgeBrainClientOptions) {
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.apiKey = opts.apiKey;
    this.timeoutMs = opts.timeoutMs ?? 15_000;
    this.maxRetries = opts.maxRetries ?? 2;
  }

  async checkHealth(): Promise<{ ok: boolean; detail: string }> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4000);
    try {
      const resp = await fetch(`${this.baseUrl}/api/v1/health`, {
        signal: controller.signal,
      });
      if (!resp.ok) {
        return { ok: false, detail: `HTTP ${resp.status}` };
      }
      const data = (await resp.json()) as { active_articles?: number; active_chunks?: number };
      return {
        ok: true,
        detail: `${data.active_articles ?? 0} articles / ${data.active_chunks ?? 0} chunks online`,
      };
    } catch (err) {
      return {
        ok: false,
        detail: err instanceof Error ? err.message : "Knowledge Brain unreachable",
      };
    } finally {
      clearTimeout(timer);
    }
  }

  async query(
    question: string,
    opts?: { context?: string; topK?: number; autoEscalate?: boolean }
  ): Promise<KnowledgeClientResult> {
    let delayMs = 400;
    let lastError = "Unknown Knowledge Brain error";
    let lastStatus: number | undefined;

    for (let attempt = 1; attempt <= this.maxRetries + 1; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.timeoutMs);
      try {
        const resp = await fetch(`${this.baseUrl}/api/v1/query`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-API-Key": this.apiKey,
          },
          body: JSON.stringify({
            question,
            context: opts?.context ?? null,
            top_k: opts?.topK ?? 5,
            retrieval_mode: "hybrid",
            include_images: true,
            auto_escalate: opts?.autoEscalate ?? false,
          }),
          signal: controller.signal,
        });

        clearTimeout(timer);

        if (!resp.ok) {
          lastStatus = resp.status;
          lastError = `Knowledge Brain returned HTTP ${resp.status}`;
          if (resp.status >= 500 && attempt <= this.maxRetries) {
            await new Promise((r) => setTimeout(r, delayMs));
            delayMs *= 2;
            continue;
          }
          return { available: false, error: lastError, statusCode: resp.status };
        }

        const rawJson: unknown = await resp.json();
        const parsed = KnowledgeQueryResponseSchema.safeParse(rawJson);
        if (!parsed.success) {
          return {
            available: false,
            error: `Invalid Knowledge Brain API payload: ${parsed.error.message}`,
          };
        }
        return { available: true, data: parsed.data };
      } catch (err) {
        clearTimeout(timer);
        lastError =
          err instanceof Error && err.name === "AbortError"
            ? `Knowledge Brain request timed out after ${this.timeoutMs}ms`
            : err instanceof Error
              ? err.message
              : "Network error contacting Knowledge Brain";
        if (attempt <= this.maxRetries) {
          await new Promise((r) => setTimeout(r, delayMs));
          delayMs *= 2;
        }
      }
    }

    return { available: false, error: lastError, statusCode: lastStatus };
  }
}
