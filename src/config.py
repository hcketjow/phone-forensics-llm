import os

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_DIR = os.path.join(PROJECT_DIR, "data", "results")
BIELIK_MODEL = "SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M"
OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_NUM_CTX = 4096
OLLAMA_NUM_GPU = 99
OLLAMA_WORKERS = 1
WHISPER_MODEL = "small"
CONFIDENCE_MIN = 0.60
NO_SPEECH_MAX = 0.60
YOLO_WAGI = "yolo26n.pt"
YOLO_PROG = 0.4
CAPTION_MODEL = "Salesforce/blip-image-captioning-base"
CAPTION_MAX_TOKENS = 40


def project_path(path):
    return path if os.path.isabs(path) else os.path.join(PROJECT_DIR, path)
