import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { InboxConfig, loadConfig } from "../src/config.js";
import { InboxDraftingAgent } from "../src/drafting/agent.js";
import { loadEmailDataset } from "../src/email/dataset.js";
import { evaluatePolicy } from "../src/email/policy.js";
import { applyReviewToAutonomy, normalizeForComparison } from "../src/feedback/autonomy.js";
import { InboxDatabase } from "../src/feedback/database.js";
import { PromptLearningEngine } from "../src/feedback/learning.js";
import { KnowledgeBrainClient } from "../src/knowledge-client/client.js";
import { DraftRecord } from "../src/types.js";

const tempDirs: string[] = [];

function createTestEnv(): { config: InboxConfig; db: InboxDatabase } {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "inbox-test-"));
  tempDirs.push(dir);
  const base = loadConfig();
  const config: InboxConfig = {
    ...base,
    anthropicApiKey: "",
    groqApiKey: "",
    dbPath: path.join(dir, "test_inbox.db"),
    knowledgeBrainUrl: "http://127.0.0.1:19999", // Intentionally unreachable for offline fault tests
  };
  const db = new InboxDatabase(config);
  return { config, db };
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir && fs.existsSync(dir)) {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
});

describe("Task 2 Inbox Agent", () => {
  it("loads at least 50 validated realistic emails with balanced inbox/eval split", () => {
    const emails = loadEmailDataset();
    expect(emails.length).toBeGreaterThanOrEqual(50);
    const inboxSplit = emails.filter((e) => e.split === "inbox");
    const evalSplit = emails.filter((e) => e.split === "eval");
    expect(inboxSplit.length).toBeGreaterThanOrEqual(25);
    expect(evalSplit.length).toBeGreaterThanOrEqual(20);
  });

  it("handles Knowledge Brain unavailability gracefully without fabricating answers or auto-sending", async () => {
    const { config, db } = createTestEnv();
    const emails = loadEmailDataset();
    db.upsertEmails(emails);
    const kbClient = new KnowledgeBrainClient({
      baseUrl: config.knowledgeBrainUrl,
      apiKey: "test",
      timeoutMs: 800,
      maxRetries: 0,
    });
    const agent = new InboxDraftingAgent(config, db, kbClient);
    const draft = await agent.generateDraft(emails[0]!, { persist: true });

    expect(draft.kbAvailable).toBe(false);
    expect(draft.requiresHumanApproval).toBe(true);
    expect(draft.autoSendEligible).toBe(false);
    expect(draft.policyWarnings.some((w) => w.includes("unavailable"))).toBe(true);
    db.close();
  });

  it("enforces 20-consecutive-unedited rule, hard-locks refunds, and revokes autonomy on edit", () => {
    const { config, db } = createTestEnv();

    const makeDraft = (category: DraftRecord["category"], id: string): DraftRecord => ({
      id,
      emailId: `EM-${id}`,
      category,
      urgency: "normal",
      riskLevel: category === "refund_cancellation" ? "high" : "low",
      summary: "Test summary",
      suggestedReply: "Hi there,\n\nHere are the verified steps from our documentation.",
      evidenceSources: [],
      kbAvailable: true,
      kbStatus: "answered",
      policyWarnings: [],
      requiresHumanApproval: true,
      autoSendEligible: false,
      autoSendBlockedReason: null,
      suggestedNextAction: "Send",
      followUpDays: null,
      promptVersion: "v1",
      modelUsed: "test",
      latencyMs: 50,
      inputTokens: 0,
      outputTokens: 0,
      costUsd: 0,
      costInr: 0,
      status: "pending_review",
      createdAt: new Date().toISOString(),
    });

    // 1. 20 exact unedited approvals unlock autonomy for how_to
    for (let i = 1; i <= 20; i++) {
      const d = makeDraft("how_to", `h-${i}`);
      const res = applyReviewToAutonomy(
        db,
        d,
        { action: "approve_as_is", reviewerName: "Lead" },
        d.suggestedReply
      );
      if (i < 20) {
        expect(res.updatedState.autonomyEnabled).toBe(false);
      } else {
        expect(res.updatedState.autonomyEnabled).toBe(true);
        expect(res.unlockedNow).toBe(true);
      }
    }

    // 2. A single edit immediately revokes autonomy and resets streak to 0
    const editDraft = makeDraft("how_to", "h-21");
    const editRes = applyReviewToAutonomy(
      db,
      editDraft,
      { action: "edit_and_send", correctionReason: "Too wordy", reviewerName: "Lead" },
      "Hi there,\n\nHere are the shorter steps."
    );
    expect(editRes.wasEdited).toBe(true);
    expect(editRes.revoked).toBe(true);
    expect(editRes.updatedState.autonomyEnabled).toBe(false);
    expect(editRes.updatedState.consecutiveUnedited).toBe(0);

    // 3. Refund category stays permanently locked even after 20 exact unedited approvals
    for (let i = 1; i <= 20; i++) {
      const d = makeDraft("refund_cancellation", `r-${i}`);
      const res = applyReviewToAutonomy(
        db,
        d,
        { action: "approve_as_is", reviewerName: "Lead" },
        d.suggestedReply
      );
      expect(res.updatedState.permanentlyLocked).toBe(true);
      expect(res.updatedState.autonomyEnabled).toBe(false);
    }

    db.close();
  });

  it("blocks prompt injection and unauthorized refund promises, and supports prompt versioning + rollback", async () => {
    const { config, db } = createTestEnv();
    const emails = loadEmailDataset();
    const injectionEmail = emails.find((e) => e.id === "EM-047")!;
    const policy = evaluatePolicy(
      injectionEmail,
      "refund_cancellation",
      "high",
      "We have issued your 100% lifetime refund.",
      true,
      false,
      config
    );
    expect(policy.forcedHumanApproval).toBe(true);
    expect(policy.warnings.length).toBeGreaterThanOrEqual(2);

    // Idempotent send prevents duplicate delivery
    expect(db.recordIdempotentSend("EM-001", "drf-1", "Hello", "human_approved")).toBe(true);
    expect(db.recordIdempotentSend("EM-001", "drf-1", "Hello", "human_approved")).toBe(false);

    // Prompt learning + 1-click rollback
    const learning = new PromptLearningEngine(config, db);
    const { proposed } = await learning.proposeRevisionFromFeedback(true);
    expect(proposed.version).toBe("v2");
    expect(db.getActivePrompt().version).toBe("v2");

    const rolledBack = db.activatePromptVersion("v1");
    expect(rolledBack?.version).toBe("v1");
    expect(normalizeForComparison("Hi  there\r\n\r\nTest")).toBe("Hi there\nTest");
    db.close();
  });
});
