from ultralytics import YOLO
from config import YOLO_WAGI

model = YOLO(YOLO_WAGI)
results = model("data/woman.jpg")
results[0].show()
