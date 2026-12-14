import { AutonomyCategoryState, DraftRecord, ReviewDecision } from "../types.js";
import { InboxDatabase } from "./database.js";

/**
 * Documented comparison rule for "without changing":
 * Normalize line endings and collapse repeated whitespace, then compare exact text equality.
 * Any wording, factual, or tone modification counts as an edit and resets the 20-streak counter.
 */
export function normalizeForComparison(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/[ \t]+/g, " ").replace(/\n{2,}/g, "\n").trim();
}

export function computeWordSimilarity(a: string, b: string): number {
  const normA = normalizeForComparison(a);
  const normB = normalizeForComparison(b);
  if (normA === normB) return 1.0;
  const wordsA = new Set(normA.toLowerCase().split(/\s+/).filter(Boolean));
  const wordsB = new Set(normB.toLowerCase().split(/\s+/).filter(Boolean));
  if (wordsA.size === 0 && wordsB.size === 0) return 1.0;
  let intersection = 0;
  for (const w of wordsA) {
    if (wordsB.has(w)) intersection++;
  }
  const union = wordsA.size + wordsB.size - intersection;
  return union === 0 ? 1.0 : Number((intersection / union).toFixed(3));
}

export interface AutonomyUpdateResult {
  wasEdited: boolean;
  similarity: number;
  updatedState: AutonomyCategoryState;
  revoked: boolean;
  unlockedNow: boolean;
}

/**
 * Implements the 20-consecutive-unedited-draft rule with hard safety locks and automatic revocation.
 */
export function applyReviewToAutonomy(
  db: InboxDatabase,
  draft: DraftRecord,
  decision: ReviewDecision,
  finalReply: string
): AutonomyUpdateResult {
  const state = db.getAutonomyState(draft.category);
  const normDraft = normalizeForComparison(draft.suggestedReply);
  const normFinal = normalizeForComparison(finalReply);
  const exactUnedited = normDraft === normFinal;
  const similarity = computeWordSimilarity(draft.suggestedReply, finalReply);
  const wasEdited = decision.action !== "approve_as_is" || !exactUnedited;

  let revoked = false;
  let unlockedNow = false;
  let revocationNote: string | undefined;

  if (decision.action === "approve_as_is" && !wasEdited && draft.policyWarnings.length === 0) {
    state.totalApproved += 1;
    state.consecutiveUnedited += 1;
    if (!state.permanentlyLocked && !state.autonomyEnabled && state.consecutiveUnedited >= state.threshold) {
      state.autonomyEnabled = true;
      unlockedNow = true;
    }
  } else {
    if (decision.action === "edit_and_send" || (decision.action === "approve_as_is" && wasEdited)) {
      state.totalEdited += 1;
    } else {
      state.totalRejected += 1;
    }
    if (state.autonomyEnabled) {
      revoked = true;
      revocationNote = `Autonomy automatically revoked after ${decision.action} on email ${draft.emailId} (reason: ${decision.correctionReason || "human edit/rejection"}).`;
      state.autonomyEnabled = false;
    }
    state.consecutiveUnedited = 0;
  }

  state.lastUpdatedAt = new Date().toISOString();
  db.updateAutonomyState(state, revocationNote);

  return {
    wasEdited,
    similarity,
    updatedState: state,
    revoked,
    unlockedNow,
  };
}
