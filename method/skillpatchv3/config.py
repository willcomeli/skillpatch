from pydantic import BaseModel, ConfigDict, Field, model_validator


class V3Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    top_k_similar_success: int = Field(default=3, ge=1)
    coarse_retrieval_size: int = Field(default=6, ge=1)
    retrieval_alpha: float = Field(default=0.7, ge=0, le=1)
    enable_llm_rerank: bool = False
    min_attr_confidence: float = Field(default=0.6, ge=0, le=1)
    min_anchor_support: int = Field(default=2, ge=1)
    small_sample_threshold: int = Field(default=4, ge=1)
    singleton_confidence: float = Field(default=0.85, ge=0, le=1)
    gap_cluster_threshold: float = Field(default=0.75, ge=-1, le=1)
    max_bundle_snippets: int = Field(default=5, ge=1)
    max_bundle_successes: int = Field(default=5, ge=1)
    max_obs_chars: int = Field(default=600, ge=50)
    max_local_pos: int = Field(default=3, ge=1)
    max_local_neg: int = Field(default=3, ge=0)
    max_calib_iters: int = Field(default=3, ge=1)
    regression_penalty: float = Field(default=2.0, ge=0)
    max_global_reg_tasks: int = Field(default=20, ge=1)
    max_regression_tolerance: int = Field(default=0, ge=0)
    structured_retries: int = Field(default=2, ge=0, le=5)
    unscored_execution_retries: int = Field(default=2, ge=0, le=5)
    random_seed: int = 100

    @model_validator(mode="after")
    def consistent(self):
        if self.coarse_retrieval_size < self.top_k_similar_success:
            raise ValueError("coarse_retrieval_size must cover top_k_similar_success")
        if self.singleton_confidence < self.min_attr_confidence:
            raise ValueError("singleton_confidence must not weaken attribution filtering")
        return self
