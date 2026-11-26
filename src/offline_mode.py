import os

OFFLINE_ENVIRONMENT = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "YOLO_OFFLINE": "1",
    "DO_NOT_TRACK": "1",
}

for variable, value in OFFLINE_ENVIRONMENT.items():
    os.environ.setdefault(variable, value)

LOCAL_FILES_ONLY = os.environ["HF_HUB_OFFLINE"] == "1"
