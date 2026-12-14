import { z } from "zod";

export const EmailCategorySchema = z.enum([
  "how_to",
  "troubleshooting",
  "project_request",
  "refund_cancellation",
  "complaint",
  "quote_request",
  "follow_up",
]);
export type EmailCategory = z.infer<typeof EmailCategorySchema>;

export const RiskLevelSchema = z.enum(["low", "medium", "high"]);
export type RiskLevel = z.infer<typeof RiskLevelSchema>;

export const UrgencySchema = z.enum(["low", "normal", "high", "urgent"]);
export type Urgency = z.infer<typeof UrgencySchema>;

export const CustomerEmailSchema = z.object({
  id: z.string().min(1),
  senderName: z.string().min(1),
  senderEmail: z.string().email(),
  subject: z.string().min(1),
  body: z.string().min(1),
  receivedAt: z.string().min(1),
  threadContext: z.string().optional(),
  split: z.enum(["inbox", "eval"]).default("inbox"),
  expectedCategory: EmailCategorySchema.optional(),
  expectedRisk: RiskLevelSchema.optional(),
  expectedEscalation: z.boolean().optional(),
  expectedKeywords: z.array(z.string()).optional(),
});
export type CustomerEmail = z.infer<typeof CustomerEmailSchema>;

export const KnowledgeCitationSchema = z.object({
  article_id: z.string(),
  title: z.string(),
  url: z.string(),
  section: z.string().default(""),
  snippet: z.string().default(""),
  source_type: z.enum(["article", "image", "expert"]).default("article"),
  relevance: z.number(),
});
export type KnowledgeCitation = z.infer<typeof KnowledgeCitationSchema>;

export const KnowledgeQueryResponseSchema = z.object({
  answer: z.string(),
  status: z.enum(["answered", "insufficient_evidence"]),
  sources: z.array(KnowledgeCitationSchema).default([]),
  confidence: z.number(),
  needs_human: z.boolean(),
  escalation_id: z.string().nullable().optional(),
  reasoning: z.string().default(""),
  model_used: z.string().default(""),
  latency_ms: z.number().default(0),
});
export type KnowledgeQueryResponse = z.infer<typeof KnowledgeQueryResponseSchema>;

export const StructuredDraftOutputSchema = z.object({
  category: EmailCategorySchema,
  urgency: UrgencySchema,
  riskLevel: RiskLevelSchema,
  summary: z.string().min(5),
  suggestedReply: z.string().min(10),
  needsExpertEscalation: z.boolean(),
  escalationReason: z.string().default(""),
  suggestedNextAction: z.string().default("Send reply after human review"),
  followUpDays: z.number().int().min(0).max(90).nullable().default(null),
  citedUrls: z.array(z.string()).default([]),
});
export type StructuredDraftOutput = z.infer<typeof StructuredDraftOutputSchema>;

export const DraftRecordSchema = z.object({
  id: z.string(),
  emailId: z.string(),
  category: EmailCategorySchema,
  urgency: UrgencySchema,
  riskLevel: RiskLevelSchema,
  summary: z.string(),
  suggestedReply: z.string(),
  evidenceSources: z.array(KnowledgeCitationSchema),
  kbAvailable: z.boolean(),
  kbStatus: z.string(),
  policyWarnings: z.array(z.string()),
  requiresHumanApproval: z.boolean(),
  autoSendEligible: z.boolean(),
  autoSendBlockedReason: z.string().nullable(),
  suggestedNextAction: z.string(),
  followUpDays: z.number().int().nullable(),
  promptVersion: z.string(),
  modelUsed: z.string(),
  latencyMs: z.number().int(),
  inputTokens: z.number().int(),
  outputTokens: z.number().int(),
  costUsd: z.number(),
  costInr: z.number(),
  status: z.enum(["pending_review", "approved_sent", "edited_sent", "rejected_replaced", "escalated", "auto_sent"]),
  createdAt: z.string(),
});
export type DraftRecord = z.infer<typeof DraftRecordSchema>;

export const ReviewDecisionSchema = z.object({
  action: z.enum(["approve_as_is", "edit_and_send", "reject_and_replace", "escalate"]),
  finalReply: z.string().optional(),
  correctionReason: z.string().max(500).optional(),
  reviewerName: z.string().min(1).max(100).default("Support Lead"),
});
export type ReviewDecision = z.infer<typeof ReviewDecisionSchema>;

export interface AutonomyCategoryState {
  category: EmailCategory;
  consecutiveUnedited: number;
  threshold: number;
  permanentlyLocked: boolean;
  lockReason: string | null;
  autonomyEnabled: boolean;
  totalApproved: number;
  totalEdited: number;
  totalRejected: number;
  lastUpdatedAt: string;
}

export interface PromptVersionRecord {
  version: string;
  guidelines: string;
  changeSummary: string;
  parentVersion: string | null;
  isActive: boolean;
  createdAt: string;
}
