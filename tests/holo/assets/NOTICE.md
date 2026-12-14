Test photos for the Hologram Mode end-to-end test (`tests/test_hologram_e2e.py`), used as a fake webcam feed:

- `right_hands.jpg`: two open hands
- `fist.jpg`: a closed fist
- `thumb_up.jpg`: a thumbs-up (the tests also turn it upside down to get a thumbs-down)

Source: MediaPipe's public test assets (https://storage.googleapis.com/mediapipe-assets/), part of the Apache-2.0
licensed google-ai-edge/mediapipe project. They are used only by the test suite; Jarvis never ships or sends them.

`real_hands.json` holds landmarks produced by running MediaPipe's hand model on these and a few other MediaPipe test photos.
