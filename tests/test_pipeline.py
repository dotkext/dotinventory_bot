"""End-to-end check with the real withoutBG model.

The weights are ~430 MB and the first run downloads them, so this is opt-in:
    RUN_MODEL_TESTS=1 python -m unittest tests.test_pipeline -v
"""

import io
import os
import unittest

from PIL import Image, ImageDraw

from dotinventory import BackgroundRemover, RemoverConfig


def _product_photo() -> bytes:
    canvas = Image.new("RGB", (640, 480), (238, 240, 246))
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((180, 90, 460, 370), fill=(220, 92, 60))
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=92)
    return buffer.getvalue()


@unittest.skipUnless(
    os.environ.get("RUN_MODEL_TESTS") == "1",
    "set RUN_MODEL_TESTS=1 to load the 430 MB model",
)
class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.remover = BackgroundRemover(RemoverConfig(max_side=1024))
        cls.remover.warmup()

    def test_background_is_transparent_and_subject_is_not(self):
        result = self.remover.process(_product_photo())

        with Image.open(io.BytesIO(result.data)) as cutout:
            self.assertEqual(cutout.mode, "RGBA")
            self.assertEqual(cutout.size, (640, 480))
            alpha = cutout.getchannel("A")
            self.assertLess(alpha.getpixel((2, 2)), 32)
            self.assertGreater(alpha.getpixel((320, 230)), 200)

        self.assertEqual(result.extension, "png")
        self.assertIsNotNone(result.subject_ratio)
        self.assertGreater(result.subject_ratio or 0, 0.05)
        self.assertEqual(result.notes, ())

    def test_bad_bytes_are_a_user_error(self):
        with self.assertRaises(Exception) as caught:
            self.remover.process(b"definitely not an image")
        self.assertIn("image", str(caught.exception).lower())

    def test_large_images_are_scaled_before_inference(self):
        remover = BackgroundRemover(RemoverConfig(max_side=200))
        result = remover.process(_product_photo())
        self.assertLessEqual(max(result.width, result.height), 200)
        self.assertIn("scaled to fit", result.notes)


if __name__ == "__main__":
    unittest.main()