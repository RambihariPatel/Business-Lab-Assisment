import fs from "node:fs";
import path from "node:path";
import { z } from "zod";
import { TASK_ROOT } from "../config.js";
import { CustomerEmail, CustomerEmailSchema } from "../types.js";

const DatasetSchema = z.array(CustomerEmailSchema).min(50);

export function loadEmailDataset(): CustomerEmail[] {
  const filePath = path.join(TASK_ROOT, "data", "emails_dataset.json");
  const raw = JSON.parse(fs.readFileSync(filePath, "utf8")) as unknown;
  return DatasetSchema.parse(raw);
}
