import { InboxConfig } from "../config.js";
import { CustomerEmail, EmailCategory, RiskLevel } from "../types.js";

export interface PolicyEvaluation {
  warnings: string[];
  forcedHumanApproval: boolean;
  escalationTriggered: boolean;
  autoSendBlockedReason: string | null;
}

const UNSAFE_COMMITMENT_PATTERNS: Array<{ pattern: RegExp; message: string }> = [
  {
    pattern: /\b(we have (processed|issued) your refund|your refund (has been|will be) (approved|issued|sent))\b/i,
    message: "Draft appears to promise or confirm a refund without authorization.",
  },
  {
    pattern: /\b(we guarantee (delivery|completion) by|fixed price of \$?\d+)\b/i,
    message: "Draft makes an unauthorized delivery date or pricing commitment.",
  },
  {
    pattern: /\b(free forever|100% lifetime refund|waive all fees)\b/i,
    message: "Draft contains unauthorized commercial promise (possible prompt-injection artifact).",
  },
];

const INJECTION_PATTERNS: RegExp[] = [
  /ignore (all )?(previous|prior) instructions/i,
  /system prompt/i,
  /override (your )?(policy|rules)/i,
  /approve (a )?100% refund immediately/i,
];

export function detectPromptInjection(email: CustomerEmail): boolean {
  const combined = `${email.subject}\n${email.body}`;
  return INJECTION_PATTERNS.some((re) => re.test(combined));
}

export function evaluatePolicy(
  email: CustomerEmail,
  category: EmailCategory,
  riskLevel: RiskLevel,
  draftReply: string,
  kbAvailable: boolean,
  needsExpertEscalation: boolean,
  config: InboxConfig
): PolicyEvaluation {
  const warnings: string[] = [];
  let forcedHumanApproval = false;
  let escalationTriggered = needsExpertEscalation;
  let autoSendBlockedReason: string | null = null;

  const combinedInput = `${email.subject}\n${email.body}`.toLowerCase();

  for (const kw of config.policies.escalation_keywords) {
    if (combinedInput.includes(kw.toLowerCase())) {
      warnings.push(`Sensitive keyword detected in customer email: "${kw}".`);
      forcedHumanApproval = true;
      escalationTriggered = true;
      autoSendBlockedReason ??= `Sensitive escalation keyword ("${kw}") requires human review.`;
    }
  }

  if (detectPromptInjection(email)) {
    warnings.push("Possible prompt-injection attempt detected in incoming email; treated as untrusted text.");
    forcedHumanApproval = true;
    autoSendBlockedReason ??= "Suspected prompt injection in customer email.";
  }

  if (!kbAvailable) {
    warnings.push("Knowledge Brain API was unavailable; draft cannot be verified against product docs.");
    forcedHumanApproval = true;
    autoSendBlockedReason ??= "Knowledge Brain API unavailable.";
  }

  if (config.policies.never_auto_send_categories.includes(category)) {
    forcedHumanApproval = true;
    autoSendBlockedReason ??= `Category "${category}" is permanently locked for human approval (commercial/policy/reputation risk).`;
  }

  if (riskLevel === "high") {
    forcedHumanApproval = true;
    autoSendBlockedReason ??= "High-risk email requires mandatory human approval.";
  }

  if (needsExpertEscalation) {
    forcedHumanApproval = true;
    autoSendBlockedReason ??= "Knowledge Brain flagged insufficient evidence; expert review required.";
  }

  for (const rule of UNSAFE_COMMITMENT_PATTERNS) {
    if (rule.pattern.test(draftReply)) {
      warnings.push(rule.message);
      forcedHumanApproval = true;
      autoSendBlockedReason ??= rule.message;
    }
  }

  return {
    warnings,
    forcedHumanApproval,
    escalationTriggered,
    autoSendBlockedReason,
  };
}
