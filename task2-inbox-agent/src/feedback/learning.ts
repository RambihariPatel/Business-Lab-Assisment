import Anthropic from "@anthropic-ai/sdk";
import { InboxConfig } from "../config.js";
import { PromptVersionRecord } from "../types.js";
import { InboxDatabase } from "./database.js";

/**
 * Self-Improvement Engine:
 * Analyzes human edits/rejections stored in SQLite, synthesizes a concrete candidate
 * prompt version (v2, v3, ...), and lets reviewers promote or roll back safely.
 */
export class PromptLearningEngine {
  private readonly client: Anthropic | null;

  constructor(
    private readonly config: InboxConfig,
    private readonly db: InboxDatabase
  ) {
    this.client = config.anthropicApiKey
      ? new Anthropic({ apiKey: config.anthropicApiKey })
      : null;
  }

  async proposeRevisionFromFeedback(activate = false): Promise<{
    proposed: PromptVersionRecord;
    analyzedEdits: number;
  }> {
    const active = this.db.getActivePrompt();
    const reviews = this.db.listReviews(30).filter((r) => r.wasEdited || r.action !== "approve_as_is");

    if (reviews.length === 0) {
      const fallback = this.db.createPromptVersion(
        `${active.guidelines}\n6. Keep paragraphs under 3 sentences and include explicit next-step timelines where appropriate.`,
        "No human edits recorded yet; added conciseness & clarity guideline.",
        active.version,
        activate
      );
      return { proposed: fallback, analyzedEdits: 0 };
    }

    const editSummaryBlock = reviews
      .slice(0, 10)
      .map(
        (r, idx) =>
          `Edit #${idx + 1} (${r.category}, action=${r.action}, similarity=${r.editSimilarity}):\n` +
          `Reason: ${r.correctionReason || "Not specified"}\n` +
          `Original Draft: ${r.generatedDraft.slice(0, 300)}\n` +
          `Human Final: ${r.finalSentReply.slice(0, 300)}`
      )
      .join("\n---\n");

    if (!this.client && !this.config.groqApiKey) {
      const reasons = reviews
        .map((r) => r.correctionReason)
        .filter((x) => x.trim().length > 0)
        .slice(0, 3);
      const addedRule =
        reasons.length > 0
          ? `Learned from ${reviews.length} human edits: ${reasons.join("; ")}.`
          : `Learned from ${reviews.length} human edits: tighten tone, keep action steps concise, and avoid over-promising.`;
      const proposed = this.db.createPromptVersion(
        `${active.guidelines}\n6. ${addedRule}`,
        `Synthesized from ${reviews.length} human corrections (offline rule distiller).`,
        active.version,
        activate
      );
      return { proposed, analyzedEdits: reviews.length };
    }

    if (!this.client && this.config.groqApiKey) {
      const resp = await fetch("https://api.groq.com/openai/v1/chat/completions", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.config.groqApiKey}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          model: this.config.groqStrongModel,
          temperature: 0.1,
          max_tokens: 700,
          messages: [
            {
              role: "system",
              content:
                "You improve customer support drafting guidelines based on real human edits. " +
                "Keep guidelines concise (5-8 numbered rules). Preserve all safety rules (no unauthorized refunds/quotes/hallucinations).",
            },
            {
              role: "user",
              content:
                `Current active guidelines (${active.version}):\n${active.guidelines}\n\n` +
                `Recent human corrections:\n${editSummaryBlock}\n\n` +
                "Return ONLY the revised numbered guidelines list (5-8 crisp rules) addressing the recurring patterns.",
            },
          ],
        }),
      });
      const data = (await resp.json()) as {
        choices?: Array<{ message?: { content?: string } }>;
      };
      const newGuidelines = data.choices?.[0]?.message?.content?.trim() || active.guidelines;
      const proposed = this.db.createPromptVersion(
        newGuidelines,
        `Groq (${this.config.groqStrongModel}) reflection across ${reviews.length} human edits.`,
        active.version,
        activate
      );
      return { proposed, analyzedEdits: reviews.length };
    }

    const resp = await this.client!.messages.create({
      model: this.config.claudeStrongModel,
      max_tokens: 700,
      temperature: 0.1,
      system:
        "You improve customer support drafting guidelines based on real human edits. " +
        "Keep guidelines concise (5-8 numbered rules). Preserve all safety rules (no unauthorized refunds/quotes/hallucinations).",
      messages: [
        {
          role: "user",
          content:
            `Current active guidelines (${active.version}):\n${active.guidelines}\n\n` +
            `Recent human corrections:\n${editSummaryBlock}\n\n` +
            "Return ONLY the revised numbered guidelines list (5-8 crisp rules) addressing the recurring patterns.",
        },
      ],
    });

    const newGuidelines = resp.content
      .filter((b): b is Anthropic.TextBlock => b.type === "text")
      .map((b) => b.text)
      .join("\n")
      .trim();

    const proposed = this.db.createPromptVersion(
      newGuidelines || active.guidelines,
      `Claude reflection across ${reviews.length} human edits/rejections.`,
      active.version,
      activate
    );
    return { proposed, analyzedEdits: reviews.length };
  }
}
