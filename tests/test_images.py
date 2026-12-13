import io
import unittest

from PIL import Image

from dotinventory import ProcessingError, flatten_to_jpeg
from dotinventory.images import decode_image, encode_alpha, subject_ratio


def _rgba() -> Image.Image:
    image = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
    for x in range(10, 30):
        for y in range(5, 25):
            image.putpixel((x, y), (200, 50, 40, 255))
    return image


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class DecodeTests(unittest.TestCase):
    def test_decodes_png(self):
        image = decode_image(_png(_rgba()))
        self.assertEqual(image.size, (40, 30))

    def test_rejects_garbage(self):
        with self.assertRaises(ProcessingError):
            decode_image(b"not an image at all")

    def test_rejects_truncated_png(self):
        payload = _png(_rgba())[:20]
        with self.assertRaises(ProcessingError):
            decode_image(payload)


class EncodeTests(unittest.TestCase):
    def test_stays_png_when_it_fits(self):
        data, extension = encode_alpha(_rgba(), 10 * 1024 * 1024)
        self.assertEqual(extension, "png")
        with Image.open(io.BytesIO(data)) as back:
            self.assertEqual(back.mode, "RGBA")
            self.assertEqual(back.getpixel((0, 0))[3], 0)

    def test_fails_when_impossible(self):
        with self.assertRaises(ProcessingError):
            encode_alpha(_rgba(), 10)


class PreviewTests(unittest.TestCase):
    def test_flattens_alpha_onto_white(self):
        preview = flatten_to_jpeg(_png(_rgba()), max_side=20)
        with Image.open(io.BytesIO(preview)) as out:
            self.assertEqual(out.format, "JPEG")
            self.assertLessEqual(max(out.size), 20)
            self.assertTrue(all(channel > 245 for channel in out.getpixel((0, 0))))
            centre = out.getpixel((out.width // 2, out.height // 2))
            self.assertGreater(centre[0], 150)
            self.assertLess(centre[2], 120)


class SubjectTests(unittest.TestCase):
    def test_counts_kept_pixels(self):
        self.assertAlmostEqual(subject_ratio(_rgba().getchannel("A")), (20 * 20) / (40 * 30))


if __name__ == "__main__":
    unittest.main()