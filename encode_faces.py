import face_recognition
import pickle
import os

known_encodings = []
known_names = []

dataset_dir = "dataset"

for person_name in os.listdir(dataset_dir):
    person_dir = os.path.join(dataset_dir,person_name)

    if os.path.isdir(person_dir):
      for filename in os.listdir(person_dir):
         image_path = os.path.join (person_dir,filename)

         image = face_recognition.load_image_file(image_path)
         encodings = face_recognition.face_encodings(image)

         if len(encodings) > 0:
            known_encodings.append(encodings[0])
            known_names.append(person_name)

print(f"Encoded {len(known_encodings)}faces")

with open("encodings.pickle", "wb") as f:
   pickle.dump(
       {
          "encodings":known_encodings,
          "names" : known_names
       },
       f
   )

print("saved to encodings.pickle")
