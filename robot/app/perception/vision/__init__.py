"""Vision subsystem: production computer vision (detect/track/count/scene).

The pipeline emits structured perception data only; it never drives motors.
"""

from app.perception.vision.pipeline import VisionPipeline, build_pipeline

__all__ = ["VisionPipeline", "build_pipeline"]
