from picamera2 import Picamera2
import cv2
import time
import os

PERSON = "YourName"   # folder name = name shown on screen

os.makedirs(f"dataset/{PERSON}",exist_ok=True)

picam2 = Picamera2()
picam2.configure(picam2.create_preview_configuration(main={"size":(640,480)}))
picam2.start()
time.sleep(2)

count = 0
print("Press SPACE to Capture Photo")
print("Press ESC to stop")
print("Take at least 15-25 photo of your face from different angles")

while True:
    frame = picam2.capture_array()
    frame =cv2.cvtColor(frame,cv2.COLOR_RGB2BGR)
    cv2.imshow("Capture Faces - SPACE = take photo, ESC = quit", frame)

    key = cv2.waitKey(1) & 0xFF
    if key == 27:  # ESC
       break
    elif key == 32: #SPACE
        count += 1
        filename = f"dataset/{PERSON}/{PERSON}_{count:03d}.jpg"
        cv2.imwrite(filename, frame)
        print(f"Saved Photo {count}")

cv2.destroyAllWindows()
picam2.stop()
print(f"Done! Total Photos:{count}")
