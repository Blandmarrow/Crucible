export interface TagOptionModel {
  model: string;
  ok: boolean;
  vision_status?: "passed" | "unchecked" | "failed" | "capped";
  checked_at: string;
  detail: string;
  image_tokens?: number | null;
  image_tokens_512?: number | null;
  max_image_px?: number | null;
  vision_regime?: string | null;
  recommended_batch_mode?: string | null;
  capped_by_probe?: boolean;
  failed_px?: number | null;
}

export interface TagOptionProvider {
  id: string;
  name: string;
  host: string;
  default_model: string;
  is_remote: boolean;
  is_billed: boolean;
  max_image_px: number;
  max_concurrent: number;
  warning?: string | null;
  models: TagOptionModel[];
}

export interface TagOptionsOut {
  providers: TagOptionProvider[];
  images_off: number;
}
