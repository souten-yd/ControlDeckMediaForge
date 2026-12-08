"""文でのマスク作り（sprite_mask）の変換。モデルは動かさず、sam3-server の返事の形で確かめる。

守るのは、(1) 検出の和が正しい寸法の 2 値マスクになる、(2) 何も無ければ成功に見せず落とす、
(3) 描き直しがマスクの外へ漏れても元の画素へ戻る、の 3 つ。
"""

import base64

import pytest
from PIL import Image

from mediaforge.sprite_mask import MaskError, build_mask, decode_detection_mask, detect, restore_outside


def _detection(width, height, box):
    image = Image.new("L", (width, height), 0)
    image.paste(255, box)
    return {"mask": {"width": width, "height": height,
                     "mask_base64": base64.b64encode(image.tobytes()).decode()}}


def test_detections_are_unioned_and_resized_to_the_target():
    mask = build_mask([_detection(64, 64, (0, 0, 16, 16)), _detection(64, 64, (48, 48, 64, 64))],
                      (128, 128), grow=0)
    assert mask.size == (128, 128)
    assert mask.getpixel((4, 4)) == 255 and mask.getpixel((124, 124)) == 255
    assert mask.getpixel((64, 64)) == 0


def test_grow_widens_the_mask_outward():
    base = build_mask([_detection(32, 32, (10, 10, 20, 20))], (32, 32), grow=0)
    grown = build_mask([_detection(32, 32, (10, 10, 20, 20))], (32, 32), grow=3)
    assert base.getpixel((8, 15)) == 0 and grown.getpixel((8, 15)) == 255


def test_no_detection_fails_instead_of_returning_an_empty_mask():
    with pytest.raises(MaskError) as caught:
        build_mask([], (32, 32))
    assert caught.value.code == "no_detection"
    with pytest.raises(MaskError):
        build_mask([_detection(8, 8, (0, 0, 0, 0))], (32, 32))


def test_malformed_mask_is_rejected():
    with pytest.raises(MaskError) as caught:
        decode_detection_mask({"width": 4, "height": 4, "mask_base64": base64.b64encode(b"xx").decode()})
    assert caught.value.code == "invalid_detection"


def test_restore_outside_puts_the_base_back_outside_the_mask():
    base = Image.new("RGBA", (16, 16), (10, 20, 30, 255))
    edited = Image.new("RGBA", (16, 16), (200, 0, 0, 255))
    mask = Image.new("L", (16, 16), 0)
    mask.paste(255, (0, 0, 8, 16))
    result = restore_outside(base, edited, mask)
    assert result.getpixel((2, 8))[:3] == (200, 0, 0)
    assert result.getpixel((12, 8))[:3] == (10, 20, 30)


def test_detect_refuses_a_non_loopback_endpoint():
    with pytest.raises(MaskError) as caught:
        detect("/x.png", "hair", endpoint="http://192.0.2.1:8080")
    assert caught.value.code == "endpoint_not_loopback"
