import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import dotenv from "dotenv";
import yaml from "js-yaml";
import { z } from "zod";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

export const TASK_ROOT = path.resolve(__dirname, "..");
export const REPO_ROOT = path.resolve(TASK_ROOT, "..");

dotenv.config({ path: path.join(REPO_ROOT, ".env") });
dotenv.config({ path: path.join(TASK_ROOT, ".env") });

const BusinessYamlSchema = z.object({
  business: z
    .object({
      name: z.string().default("Brilliant Directories Tech Consulting"),
      product_name: z.string().default("Brilliant Directories"),
      support_email: z.string().default("support@bd-consulting.example"),
      brand_voice: z.string().default("Helpful, clear, concise, and professional."),
    })
    .default({}),
  inbox_policies: z
    .object({
      autonomy_streak_threshold: z.number().int().positive().default(20),
      never_auto_send_categories: z
        .array(z.string())
        .default(["refund_cancellation", "complaint", "quote_request", "project_request"]),
      autonomy_eligible_categories: z
        .array(z.string())
        .default(["how_to", "troubleshooting", "follow_up"]),
      escalation_keywords: z
        .array(z.string())
        .default(["lawyer", "legal", "chargeback", "gdpr", "data breach", "hacked", "lawsuit"]),
    })
    .default({}),
});

export interface InboxConfig {
  port: number;
  anthropicApiKey: string;
  groqApiKey: string;
  claudeFastModel: string;
  claudeStrongModel: string;
  groqFastModel: string;
  groqStrongModel: string;
  activeFastModel: string;
  activeStrongModel: string;
  knowledgeBrainUrl: string;
  knowledgeBrainApiKey: string;
  dbPath: string;
  usdToInr: number;
  business: z.infer<typeof BusinessYamlSchema>["business"];
  policies: z.infer<typeof BusinessYamlSchema>["inbox_policies"];
}

function loadBusinessYaml(): z.infer<typeof BusinessYamlSchema> {
  const cfgPath = path.join(REPO_ROOT, "business_config.yaml");
  if (!fs.existsSync(cfgPath)) {
    return BusinessYamlSchema.parse({});
  }
  const raw = yaml.load(fs.readFileSync(cfgPath, "utf8"));
  return BusinessYamlSchema.parse(raw ?? {});
}

export function loadConfig(): InboxConfig {
  const parsedYaml = loadBusinessYaml();
  const dbPath =
    process.env.TASK2_DB_PATH ?? path.join(TASK_ROOT, "data", "inbox_agent.db");
  fs.mkdirSync(path.dirname(dbPath), { recursive: true });

  const envThreshold = process.env.AUTONOMY_STREAK_THRESHOLD
    ? Number.parseInt(process.env.AUTONOMY_STREAK_THRESHOLD, 10)
    : undefined;

  const anthropicApiKey = process.env.ANTHROPIC_API_KEY ?? "";
  const groqApiKey = process.env.GROQ_API_KEY ?? "";
  const claudeFastModel = process.env.CLAUDE_FAST_MODEL ?? "claude-haiku-4-5-20251001";
  const claudeStrongModel = process.env.CLAUDE_STRONG_MODEL ?? "claude-sonnet-4-5-20250929";
  const groqFastModel = process.env.GROQ_FAST_MODEL ?? "openai/gpt-oss-20b";
  const groqStrongModel = process.env.GROQ_STRONG_MODEL ?? "openai/gpt-oss-120b";

  return {
    port: Number.parseInt(process.env.TASK2_PORT ?? "3000", 10),
    anthropicApiKey,
    groqApiKey,
    claudeFastModel,
    claudeStrongModel,
    groqFastModel,
    groqStrongModel,
    activeFastModel: anthropicApiKey ? claudeFastModel : groqFastModel,
    activeStrongModel: anthropicApiKey ? claudeStrongModel : groqStrongModel,
    knowledgeBrainUrl: (process.env.KNOWLEDGE_BRAIN_URL ?? "http://127.0.0.1:8001").replace(/\/+$/, ""),
    knowledgeBrainApiKey: process.env.KNOWLEDGE_BRAIN_API_KEY ?? "local-dev-token",
    dbPath,
    usdToInr: Number.parseFloat(process.env.USD_TO_INR ?? "84.0"),
    business: parsedYaml.business,
    policies: {
      ...parsedYaml.inbox_policies,
      autonomy_streak_threshold:
        envThreshold && Number.isFinite(envThreshold)
          ? envThreshold
          : parsedYaml.inbox_policies.autonomy_streak_threshold,
    },
  };
}

export function estimateCostUsd(model: string, inputTokens: number, outputTokens: number): number {
  const m = model.toLowerCase();
  let inRate = 3.0;
  let outRate = 15.0;
  if (m.includes("haiku")) {
    inRate = 1.0;
    outRate = 5.0;
  } else if (m.includes("gpt-oss-20b")) {
    inRate = 0.075;
    outRate = 0.30;
  } else if (m.includes("gpt-oss-120b")) {
    inRate = 0.15;
    outRate = 0.60;
  } else if (m.includes("qwen")) {
    inRate = 0.20;
    outRate = 0.60;
  }
  return Number((((inputTokens / 1_000_000) * inRate) + ((outputTokens / 1_000_000) * outRate)).toFixed(6));
}
