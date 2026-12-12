export type Rule = {
  senders?: string[];
  domains?: string[];
  domain_suffixes?: string[];
  subject_pattern?: string;
  exclude_subject_pattern?: string;
  exclude_subject_exact?: string;
  reason?: string;
};

export type TrainingExample = { sender: string; subject: string; label: "keep" | "clean" | "receipt" };

export type Config = {
  resource: string;
  account_root_id: number;
  account_root_name: string;
  inbox_id: number;
  inbox_name: string;
  sent_id: number;
  review_id: number;
  review_name: string;
  receipts_id: number;
  receipts_name: string;
  support_id: number;
  support_name: string;
  database: string;
  akonadi_socket: string;
  payload_root: string;
  inventory_output: string;
  protected_subject_pattern: string;
  enabled_presets: string[];
  ai_settings: {
    enabled: boolean;
    confidence_threshold: number;
    min_examples_per_class: number;
  };
  training_examples: TrainingExample[];
  cleanup_rules: Rule[];
};

export type MailExample = {
  akonadi_id: string;
  imap_uid: string;
  date: string;
  sender: string;
  from: string;
  subject: string;
  classification: "remove" | "keep";
  destination: "keep" | "review" | "receipts" | "support" | "career";
  reason: string;
  generic_category: string;
};

export type Run = { id: string; path: string; summary: string; candidates: number };
export type Candidate = { akonadi_id: string; imap_uid: string; source_id?: string; source_name?: string; account_name?: string; destination?: "review" | "receipts" | "support" | "career"; reason: string; sender: string; subject: string };
export type RunDetail = Run & { rows: Candidate[] };
export type PreviewStatus = { id: string; original: number; pending: number; already_filed: number; changed: number };
export type ToolResult = { ok: boolean; stdout: string; stderr: string };
export type CollectionInfo = { id: number; name: string; parent_id: number | null; resource: string };
