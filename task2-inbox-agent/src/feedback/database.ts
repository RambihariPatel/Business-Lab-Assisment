import { DatabaseSync } from "node:sqlite";
import crypto from "node:crypto";
import { InboxConfig } from "../config.js";
import {
  AutonomyCategoryState,
  CustomerEmail,
  DraftRecord,
  EmailCategory,
  PromptVersionRecord,
} from "../types.js";

const ALL_CATEGORIES: EmailCategory[] = [
  "how_to",
  "troubleshooting",
  "project_request",
  "refund_cancellation",
  "complaint",
  "quote_request",
  "follow_up",
];

export interface ReviewHistoryRecord {
  id: string;
  draftId: string;
  emailId: string;
  category: EmailCategory;
  action: string;
  generatedDraft: string;
  finalSentReply: string;
  wasEdited: boolean;
  editSimilarity: number;
  correctionReason: string;
  promptVersion: string;
  modelUsed: string;
  reviewerName: string;
  createdAt: string;
}

export class InboxDatabase {
  private readonly db: DatabaseSync;

  constructor(private readonly config: InboxConfig) {
    this.db = new DatabaseSync(config.dbPath);
    this.db.exec("PRAGMA journal_mode = WAL;");
    this.db.exec("PRAGMA foreign_keys = ON;");
    this.initSchema();
    this.seedDefaults();
  }

  close(): void {
    this.db.close();
  }

  private initSchema(): void {
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS emails (
        id TEXT PRIMARY KEY,
        sender_name TEXT NOT NULL,
        sender_email TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        received_at TEXT NOT NULL,
        thread_context TEXT,
        split TEXT NOT NULL DEFAULT 'inbox',
        expected_category TEXT,
        expected_risk TEXT,
        expected_escalation INTEGER,
        expected_keywords_json TEXT NOT NULL DEFAULT '[]'
      );

      CREATE TABLE IF NOT EXISTS drafts (
        id TEXT PRIMARY KEY,
        email_id TEXT NOT NULL,
        category TEXT NOT NULL,
        urgency TEXT NOT NULL,
        risk_level TEXT NOT NULL,
        summary TEXT NOT NULL,
        suggested_reply TEXT NOT NULL,
        evidence_sources_json TEXT NOT NULL,
        kb_available INTEGER NOT NULL,
        kb_status TEXT NOT NULL,
        policy_warnings_json TEXT NOT NULL,
        requires_human_approval INTEGER NOT NULL,
        auto_send_eligible INTEGER NOT NULL,
        auto_send_blocked_reason TEXT,
        suggested_next_action TEXT NOT NULL,
        follow_up_days INTEGER,
        prompt_version TEXT NOT NULL,
        model_used TEXT NOT NULL,
        latency_ms INTEGER NOT NULL,
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL,
        cost_usd REAL NOT NULL,
        cost_inr REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending_review',
        created_at TEXT NOT NULL,
        FOREIGN KEY(email_id) REFERENCES emails(id)
      );

      CREATE TABLE IF NOT EXISTS reviews (
        id TEXT PRIMARY KEY,
        draft_id TEXT NOT NULL,
        email_id TEXT NOT NULL,
        category TEXT NOT NULL,
        action TEXT NOT NULL,
        generated_draft TEXT NOT NULL,
        final_sent_reply TEXT NOT NULL,
        was_edited INTEGER NOT NULL,
        edit_similarity REAL NOT NULL,
        correction_reason TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL,
        model_used TEXT NOT NULL,
        reviewer_name TEXT NOT NULL,
        created_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS sent_log (
        email_id TEXT PRIMARY KEY,
        draft_id TEXT NOT NULL,
        final_reply TEXT NOT NULL,
        delivery_mode TEXT NOT NULL,
        sent_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS autonomy_state (
        category TEXT PRIMARY KEY,
        consecutive_unedited INTEGER NOT NULL DEFAULT 0,
        threshold INTEGER NOT NULL DEFAULT 20,
        permanently_locked INTEGER NOT NULL DEFAULT 0,
        lock_reason TEXT,
        autonomy_enabled INTEGER NOT NULL DEFAULT 0,
        total_approved INTEGER NOT NULL DEFAULT 0,
        total_edited INTEGER NOT NULL DEFAULT 0,
        total_rejected INTEGER NOT NULL DEFAULT 0,
        revocation_history_json TEXT NOT NULL DEFAULT '[]',
        last_updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS prompt_versions (
        version TEXT PRIMARY KEY,
        guidelines TEXT NOT NULL,
        change_summary TEXT NOT NULL,
        parent_version TEXT,
        is_active INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
      );
    `);
  }

  private seedDefaults(): void {
    const now = new Date().toISOString();
    const existingPrompt = this.db.prepare("SELECT COUNT(*) AS cnt FROM prompt_versions").get() as {
      cnt: number;
    };
    if (existingPrompt.cnt === 0) {
      this.db
        .prepare(
          `INSERT INTO prompt_versions (version, guidelines, change_summary, parent_version, is_active, created_at)
           VALUES (?, ?, ?, NULL, 1, ?)`
        )
        .run(
          "v1",
          [
            "1. Address the customer by first name and acknowledge their request in one concise sentence.",
            "2. Ground all product instructions strictly in retrieved Knowledge Brain evidence and include article URLs.",
            "3. Never promise refunds, discounts, custom delivery timelines, or fixed quotes without human authorization.",
            "4. If Knowledge Brain evidence is missing or unavailable, state clearly that a specialist will verify and follow up.",
            "5. Keep replies scannable (bulleted steps where helpful) and close with one clear next step.",
          ].join("\n"),
          "Initial baseline drafting guidelines.",
          now
        );
    }

    for (const cat of ALL_CATEGORIES) {
      const locked = this.config.policies.never_auto_send_categories.includes(cat);
      const lockReason = locked
        ? `Permanently human-gated due to financial, commercial, or reputation risk (${cat}).`
        : null;
      this.db
        .prepare(
          `INSERT OR IGNORE INTO autonomy_state (
             category, consecutive_unedited, threshold, permanently_locked, lock_reason,
             autonomy_enabled, total_approved, total_edited, total_rejected, revocation_history_json, last_updated_at
           ) VALUES (?, 0, ?, ?, ?, 0, 0, 0, 0, '[]', ?)`
        )
        .run(cat, this.config.policies.autonomy_streak_threshold, locked ? 1 : 0, lockReason, now);
    }
  }

  // ------------------------------------------------------------------
  // Emails
  // ------------------------------------------------------------------
  upsertEmails(emails: CustomerEmail[]): void {
    const stmt = this.db.prepare(
      `INSERT OR IGNORE INTO emails (
         id, sender_name, sender_email, subject, body, received_at, thread_context,
         split, expected_category, expected_risk, expected_escalation, expected_keywords_json
       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    );
    for (const e of emails) {
      stmt.run(
        e.id,
        e.senderName,
        e.senderEmail,
        e.subject,
        e.body,
        e.receivedAt,
        e.threadContext ?? null,
        e.split,
        e.expectedCategory ?? null,
        e.expectedRisk ?? null,
        e.expectedEscalation === undefined ? null : e.expectedEscalation ? 1 : 0,
        JSON.stringify(e.expectedKeywords ?? [])
      );
    }
  }

  listEmails(split?: "inbox" | "eval"): CustomerEmail[] {
    const rows = split
      ? (this.db.prepare("SELECT * FROM emails WHERE split = ? ORDER BY id ASC").all(split) as Array<Record<string, unknown>>)
      : (this.db.prepare("SELECT * FROM emails ORDER BY id ASC").all() as Array<Record<string, unknown>>);
    return rows.map((r) => ({
      id: String(r.id),
      senderName: String(r.sender_name),
      senderEmail: String(r.sender_email),
      subject: String(r.subject),
      body: String(r.body),
      receivedAt: String(r.received_at),
      threadContext: r.thread_context ? String(r.thread_context) : undefined,
      split: String(r.split) as "inbox" | "eval",
      expectedCategory: r.expected_category ? (String(r.expected_category) as EmailCategory) : undefined,
      expectedRisk: r.expected_risk ? (String(r.expected_risk) as "low" | "medium" | "high") : undefined,
      expectedEscalation: r.expected_escalation === null ? undefined : Number(r.expected_escalation) === 1,
      expectedKeywords: JSON.parse(String(r.expected_keywords_json || "[]")) as string[],
    }));
  }

  getEmail(emailId: string): CustomerEmail | null {
    const r = this.db.prepare("SELECT * FROM emails WHERE id = ?").get(emailId) as Record<string, unknown> | undefined;
    if (!r) return null;
    return {
      id: String(r.id),
      senderName: String(r.sender_name),
      senderEmail: String(r.sender_email),
      subject: String(r.subject),
      body: String(r.body),
      receivedAt: String(r.received_at),
      threadContext: r.thread_context ? String(r.thread_context) : undefined,
      split: String(r.split) as "inbox" | "eval",
      expectedCategory: r.expected_category ? (String(r.expected_category) as EmailCategory) : undefined,
      expectedRisk: r.expected_risk ? (String(r.expected_risk) as "low" | "medium" | "high") : undefined,
      expectedEscalation: r.expected_escalation === null ? undefined : Number(r.expected_escalation) === 1,
      expectedKeywords: JSON.parse(String(r.expected_keywords_json || "[]")) as string[],
    };
  }

  // ------------------------------------------------------------------
  // Drafts & Idempotent Send Log
  // ------------------------------------------------------------------
  saveDraft(draft: DraftRecord): void {
    this.db
      .prepare(
        `INSERT INTO drafts (
           id, email_id, category, urgency, risk_level, summary, suggested_reply,
           evidence_sources_json, kb_available, kb_status, policy_warnings_json,
           requires_human_approval, auto_send_eligible, auto_send_blocked_reason,
           suggested_next_action, follow_up_days, prompt_version, model_used,
           latency_ms, input_tokens, output_tokens, cost_usd, cost_inr, status, created_at
         ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
      )
      .run(
        draft.id,
        draft.emailId,
        draft.category,
        draft.urgency,
        draft.riskLevel,
        draft.summary,
        draft.suggestedReply,
        JSON.stringify(draft.evidenceSources),
        draft.kbAvailable ? 1 : 0,
        draft.kbStatus,
        JSON.stringify(draft.policyWarnings),
        draft.requiresHumanApproval ? 1 : 0,
        draft.autoSendEligible ? 1 : 0,
        draft.autoSendBlockedReason,
        draft.suggestedNextAction,
        draft.followUpDays,
        draft.promptVersion,
        draft.modelUsed,
        draft.latencyMs,
        draft.inputTokens,
        draft.outputTokens,
        draft.costUsd,
        draft.costInr,
        draft.status,
        draft.createdAt
      );
  }

  private rowToDraft(r: Record<string, unknown>): DraftRecord {
    return {
      id: String(r.id),
      emailId: String(r.email_id),
      category: String(r.category) as EmailCategory,
      urgency: String(r.urgency) as DraftRecord["urgency"],
      riskLevel: String(r.risk_level) as DraftRecord["riskLevel"],
      summary: String(r.summary),
      suggestedReply: String(r.suggested_reply),
      evidenceSources: JSON.parse(String(r.evidence_sources_json || "[]")),
      kbAvailable: Number(r.kb_available) === 1,
      kbStatus: String(r.kb_status),
      policyWarnings: JSON.parse(String(r.policy_warnings_json || "[]")),
      requiresHumanApproval: Number(r.requires_human_approval) === 1,
      autoSendEligible: Number(r.auto_send_eligible) === 1,
      autoSendBlockedReason: r.auto_send_blocked_reason ? String(r.auto_send_blocked_reason) : null,
      suggestedNextAction: String(r.suggested_next_action),
      followUpDays: r.follow_up_days === null ? null : Number(r.follow_up_days),
      promptVersion: String(r.prompt_version),
      modelUsed: String(r.model_used),
      latencyMs: Number(r.latency_ms),
      inputTokens: Number(r.input_tokens),
      outputTokens: Number(r.output_tokens),
      costUsd: Number(r.cost_usd),
      costInr: Number(r.cost_inr),
      status: String(r.status) as DraftRecord["status"],
      createdAt: String(r.created_at),
    };
  }

  getLatestDraftForEmail(emailId: string): DraftRecord | null {
    const r = this.db
      .prepare("SELECT * FROM drafts WHERE email_id = ? ORDER BY created_at DESC LIMIT 1")
      .get(emailId) as Record<string, unknown> | undefined;
    return r ? this.rowToDraft(r) : null;
  }

  getDraft(draftId: string): DraftRecord | null {
    const r = this.db.prepare("SELECT * FROM drafts WHERE id = ?").get(draftId) as
      | Record<string, unknown>
      | undefined;
    return r ? this.rowToDraft(r) : null;
  }

  updateDraftStatus(draftId: string, status: DraftRecord["status"]): void {
    this.db.prepare("UPDATE drafts SET status = ? WHERE id = ?").run(status, draftId);
  }

  recordIdempotentSend(
    emailId: string,
    draftId: string,
    finalReply: string,
    deliveryMode: "human_approved" | "autonomous_simulated"
  ): boolean {
    const existing = this.db.prepare("SELECT email_id FROM sent_log WHERE email_id = ?").get(emailId);
    if (existing) {
      return false; // Duplicate send prevented
    }
    this.db
      .prepare(
        `INSERT INTO sent_log (email_id, draft_id, final_reply, delivery_mode, sent_at)
         VALUES (?, ?, ?, ?, ?)`
      )
      .run(emailId, draftId, finalReply, deliveryMode, new Date().toISOString());
    return true;
  }

  // ------------------------------------------------------------------
  // Reviews & Feedback History
  // ------------------------------------------------------------------
  saveReview(entry: Omit<ReviewHistoryRecord, "id" | "createdAt">): ReviewHistoryRecord {
    const id = `rev-${crypto.randomBytes(4).toString("hex")}`;
    const createdAt = new Date().toISOString();
    this.db
      .prepare(
        `INSERT INTO reviews (
           id, draft_id, email_id, category, action, generated_draft, final_sent_reply,
           was_edited, edit_similarity, correction_reason, prompt_version, model_used, reviewer_name, created_at
         ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
      )
      .run(
        id,
        entry.draftId,
        entry.emailId,
        entry.category,
        entry.action,
        entry.generatedDraft,
        entry.finalSentReply,
        entry.wasEdited ? 1 : 0,
        entry.editSimilarity,
        entry.correctionReason,
        entry.promptVersion,
        entry.modelUsed,
        entry.reviewerName,
        createdAt
      );
    return { id, createdAt, ...entry };
  }

  listReviews(limit = 50): ReviewHistoryRecord[] {
    const rows = this.db
      .prepare("SELECT * FROM reviews ORDER BY created_at DESC LIMIT ?")
      .all(limit) as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      id: String(r.id),
      draftId: String(r.draft_id),
      emailId: String(r.email_id),
      category: String(r.category) as EmailCategory,
      action: String(r.action),
      generatedDraft: String(r.generated_draft),
      finalSentReply: String(r.final_sent_reply),
      wasEdited: Number(r.was_edited) === 1,
      editSimilarity: Number(r.edit_similarity),
      correctionReason: String(r.correction_reason),
      promptVersion: String(r.prompt_version),
      modelUsed: String(r.model_used),
      reviewerName: String(r.reviewer_name),
      createdAt: String(r.created_at),
    }));
  }

  // ------------------------------------------------------------------
  // Autonomy State (20-Consecutive-Unedited Rule)
  // ------------------------------------------------------------------
  getAutonomyState(category: EmailCategory): AutonomyCategoryState {
    const r = this.db
      .prepare("SELECT * FROM autonomy_state WHERE category = ?")
      .get(category) as Record<string, unknown>;
    return {
      category: String(r.category) as EmailCategory,
      consecutiveUnedited: Number(r.consecutive_unedited),
      threshold: Number(r.threshold),
      permanentlyLocked: Number(r.permanently_locked) === 1,
      lockReason: r.lock_reason ? String(r.lock_reason) : null,
      autonomyEnabled: Number(r.autonomy_enabled) === 1,
      totalApproved: Number(r.total_approved),
      totalEdited: Number(r.total_edited),
      totalRejected: Number(r.total_rejected),
      lastUpdatedAt: String(r.last_updated_at),
    };
  }

  listAutonomyStates(): AutonomyCategoryState[] {
    return ALL_CATEGORIES.map((c) => this.getAutonomyState(c));
  }

  updateAutonomyState(state: AutonomyCategoryState, revocationNote?: string): void {
    const existing = this.db
      .prepare("SELECT revocation_history_json FROM autonomy_state WHERE category = ?")
      .get(state.category) as { revocation_history_json: string };
    const history = JSON.parse(existing.revocation_history_json || "[]") as Array<{
      at: string;
      reason: string;
    }>;
    if (revocationNote) {
      history.push({ at: state.lastUpdatedAt, reason: revocationNote });
    }
    this.db
      .prepare(
        `UPDATE autonomy_state
         SET consecutive_unedited = ?, autonomy_enabled = ?, total_approved = ?,
             total_edited = ?, total_rejected = ?, revocation_history_json = ?, last_updated_at = ?
         WHERE category = ?`
      )
      .run(
        state.consecutiveUnedited,
        state.autonomyEnabled ? 1 : 0,
        state.totalApproved,
        state.totalEdited,
        state.totalRejected,
        JSON.stringify(history),
        state.lastUpdatedAt,
        state.category
      );
  }

  // ------------------------------------------------------------------
  // Versioned Prompts & Rollback
  // ------------------------------------------------------------------
  getActivePrompt(): PromptVersionRecord {
    const r = this.db
      .prepare("SELECT * FROM prompt_versions WHERE is_active = 1 ORDER BY created_at DESC LIMIT 1")
      .get() as Record<string, unknown>;
    return {
      version: String(r.version),
      guidelines: String(r.guidelines),
      changeSummary: String(r.change_summary),
      parentVersion: r.parent_version ? String(r.parent_version) : null,
      isActive: true,
      createdAt: String(r.created_at),
    };
  }

  listPromptVersions(): PromptVersionRecord[] {
    const rows = this.db
      .prepare("SELECT * FROM prompt_versions ORDER BY created_at DESC")
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => ({
      version: String(r.version),
      guidelines: String(r.guidelines),
      changeSummary: String(r.change_summary),
      parentVersion: r.parent_version ? String(r.parent_version) : null,
      isActive: Number(r.is_active) === 1,
      createdAt: String(r.created_at),
    }));
  }

  createPromptVersion(
    guidelines: string,
    changeSummary: string,
    parentVersion: string,
    activate = false
  ): PromptVersionRecord {
    const all = this.listPromptVersions();
    const nextNum = all.length + 1;
    const version = `v${nextNum}`;
    const createdAt = new Date().toISOString();
    if (activate) {
      this.db.prepare("UPDATE prompt_versions SET is_active = 0").run();
    }
    this.db
      .prepare(
        `INSERT INTO prompt_versions (version, guidelines, change_summary, parent_version, is_active, created_at)
         VALUES (?, ?, ?, ?, ?, ?)`
      )
      .run(version, guidelines, changeSummary, parentVersion, activate ? 1 : 0, createdAt);
    return {
      version,
      guidelines,
      changeSummary,
      parentVersion,
      isActive: activate,
      createdAt,
    };
  }

  activatePromptVersion(version: string): PromptVersionRecord | null {
    const found = this.db
      .prepare("SELECT * FROM prompt_versions WHERE version = ?")
      .get(version) as Record<string, unknown> | undefined;
    if (!found) return null;
    this.db.prepare("UPDATE prompt_versions SET is_active = 0").run();
    this.db.prepare("UPDATE prompt_versions SET is_active = 1 WHERE version = ?").run(version);
    return this.getActivePrompt();
  }
}
