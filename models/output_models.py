from typing import Optional
from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: Optional[float] = None
    unit: str = ""
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    source_reference: str = ""


class AIRun(BaseModel):
    run_id: str
    tools_or_models_used: list[str]
    assumptions: list[str]
    warnings: list[str]


class EvaluationResult(BaseModel):
    matched_items: int = 0
    missing_items: list[dict] = []
    extra_items: list[dict] = []
    quantity_differences: list[dict] = []
    overall_notes: str = ""


class TakeoffOutput(BaseModel):
    project_id: str
    trade_scope: str
    input_files_used: list[str]
    ai_run: AIRun
    line_items: list[LineItem]
    evaluation_when_gold_available: EvaluationResult
