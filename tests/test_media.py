import io

from PIL import Image

from src.media import save_jpeg


def test_an_image_in_another_format_is_saved_as_a_real_jpeg(tmp_path):
    webp = io.BytesIO()
    Image.new("RGBA", (4, 4), "red").save(webp, "WEBP")

    save_jpeg(webp.getvalue(), tmp_path / "a.jpg")

    with Image.open(tmp_path / "a.jpg") as saved:
        assert saved.format == "JPEG"
