import cors from "cors";
import express, { Request, Response } from "express";
import { z } from "zod";
import { loadConfig } from "./config.js";
import { InboxDraftingAgent } from "./drafting/agent.js";
import { loadEmailDataset } from "./email/dataset.js";
import { applyReviewToAutonomy } from "./feedback/autonomy.js";
import { InboxDatabase } from "./feedback/database.js";
import { PromptLearningEngine } from "./feedback/learning.js";
import { KnowledgeBrainClient } from "./knowledge-client/client.js";
import { CustomerEmailSchema, DraftRecord, ReviewDecisionSchema } from "./types.js";
import { renderInboxHtml } from "./ui/page.js";

export function createApp() {
  const config = loadConfig();
  const db = new InboxDatabase(config);
  db.upsertEmails(loadEmailDataset());

  const kbClient = new KnowledgeBrainClient({
    baseUrl: config.knowledgeBrainUrl,
    apiKey: config.knowledgeBrainApiKey,
  });
  const agent = new InboxDraftingAgent(config, db, kbClient);
  const learning = new PromptLearningEngine(config, db);

  const app = express();
  app.use(cors());
  app.use(express.json({ limit: "2mb" }));

  // UI Screen 2 — Inbox Review
  app.get("/", (_req: Request, res: Response) => {
    res
      .type("html")
      .send(renderInboxHtml(config.business.product_name, config.activeFastModel, config.activeStrongModel));
  });

  app.get("/api/health", async (_req: Request, res: Response) => {
    const kbHealth = await kbClient.checkHealth();
    const activePrompt = db.getActivePrompt();
    res.json({
      status: kbHealth.ok ? "ok" : "degraded",
      service: "task2-inbox-agent",
      knowledgeBrain: kbHealth,
      activePromptVersion: activePrompt.version,
      totalEmails: db.listEmails().length,
      anthropicConfigured: Boolean(config.anthropicApiKey),
    });
  });

  app.get("/api/emails", (req: Request, res: Response) => {
    const splitParam = req.query.split;
    const split = splitParam === "inbox" || splitParam === "eval" ? splitParam : undefined;
    res.json(db.listEmails(split));
  });

  app.post("/api/emails", (req: Request, res: Response) => {
    const parsed = CustomerEmailSchema.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: parsed.error.flatten() });
      return;
    }
    db.upsertEmails([parsed.data]);
    res.status(201).json(parsed.data);
  });

  app.get("/api/emails/:id/draft", (req: Request, res: Response) => {
    const emailId = String(req.params.id ?? "");
    const draft = db.getLatestDraftForEmail(emailId);
    if (!draft) {
      res.status(404).json({ error: "No draft generated for this email yet." });
      return;
    }
    res.json(draft);
  });

  app.post("/api/emails/:id/draft", async (req: Request, res: Response) => {
    const emailId = String(req.params.id ?? "");
    const email = db.getEmail(emailId);
    if (!email) {
      res.status(404).json({ error: `Email ${emailId} not found.` });
      return;
    }
    const bodySchema = z.object({ model: z.string().optional() });
    const parsed = bodySchema.safeParse(req.body ?? {});
    const draft = await agent.generateDraft(email, {
      model: parsed.success ? parsed.data.model : undefined,
      persist: true,
    });
    res.json(draft);
  });

  app.post("/api/drafts/:draftId/review", (req: Request, res: Response) => {
    const draftId = String(req.params.draftId ?? "");
    const draft = db.getDraft(draftId);
    if (!draft) {
      res.status(404).json({ error: `Draft ${draftId} not found.` });
      return;
    }
    const parsed = ReviewDecisionSchema.safeParse(req.body);
    if (!parsed.success) {
      res.status(400).json({ error: parsed.error.flatten() });
      return;
    }

    const decision = parsed.data;
    const finalReply = decision.finalReply ?? draft.suggestedReply;
    const autonomy = applyReviewToAutonomy(db, draft, decision, finalReply);

    let newStatus: DraftRecord["status"];
    if (decision.action === "approve_as_is" && !autonomy.wasEdited) {
      newStatus = "approved_sent";
    } else if (decision.action === "edit_and_send" || (decision.action === "approve_as_is" && autonomy.wasEdited)) {
      newStatus = "edited_sent";
    } else if (decision.action === "escalate") {
      newStatus = "escalated";
    } else {
      newStatus = "rejected_replaced";
    }

    db.updateDraftStatus(draft.id, newStatus);
    let sentRecorded = false;
    if (newStatus === "approved_sent" || newStatus === "edited_sent" || (newStatus === "rejected_replaced" && finalReply.trim().length > 0)) {
      sentRecorded = db.recordIdempotentSend(draft.emailId, draft.id, finalReply, "human_approved");
    }

    const review = db.saveReview({
      draftId: draft.id,
      emailId: draft.emailId,
      category: draft.category,
      action: decision.action,
      generatedDraft: draft.suggestedReply,
      finalSentReply: finalReply,
      wasEdited: autonomy.wasEdited,
      editSimilarity: autonomy.similarity,
      correctionReason: decision.correctionReason ?? "",
      promptVersion: draft.promptVersion,
      modelUsed: draft.modelUsed,
      reviewerName: decision.reviewerName,
    });

    res.json({
      review,
      draftStatus: newStatus,
      sentRecorded,
      duplicateSendPrevented: !sentRecorded && (newStatus === "approved_sent" || newStatus === "edited_sent"),
      autonomy,
    });
  });

  app.get("/api/autonomy", (_req: Request, res: Response) => {
    res.json(db.listAutonomyStates());
  });

  app.get("/api/reviews", (_req: Request, res: Response) => {
    res.json(db.listReviews(100));
  });

  app.get("/api/prompts", (_req: Request, res: Response) => {
    res.json(db.listPromptVersions());
  });

  app.post("/api/prompts/propose", async (req: Request, res: Response) => {
    const activate = Boolean((req.body as { activate?: boolean } | undefined)?.activate);
    const result = await learning.proposeRevisionFromFeedback(activate);
    res.json(result);
  });

  app.post("/api/prompts/:version/activate", (req: Request, res: Response) => {
    const version = String(req.params.version ?? "");
    const activated = db.activatePromptVersion(version);
    if (!activated) {
      res.status(404).json({ error: `Prompt version ${version} not found.` });
      return;
    }
    res.json(activated);
  });

  return { app, config, db, kbClient, agent };
}

// Start HTTP server when executed directly
const isMain = process.argv[1]?.endsWith("server.ts") || process.argv[1]?.endsWith("server.js");
if (isMain) {
  const { app, config } = createApp();
  app.listen(config.port, "127.0.0.1", () => {
    console.log(`[task2-inbox-agent] Listening on http://127.0.0.1:${config.port}`);
  });
}
