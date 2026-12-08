"""klein の adapter が LoRA を載せ替える（実機では Limbicnation/pixel-art-lora で確かめた。ここは呼び方の試験）。

目的: 前の要求の LoRA が次の生成に残らないこと、同じ指定なら載せ直さないこと。
根拠: 評価で LoRA 有り／無しを同じ worker で続けて回すため、外し忘れると「無し」の絵にも効く。
"""
from pathlib import Path

from worker_packs.image.adapters.diffusers_flux2 import DiffusersFlux2KleinAdapter


class FakePipeline:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def load_lora_weights(self, directory, weight_name, adapter_name):
        self.calls.append(("load", directory, weight_name, adapter_name))

    def set_adapters(self, names, adapter_weights):
        self.calls.append(("set", tuple(names), tuple(adapter_weights)))

    def unload_lora_weights(self):
        self.calls.append(("unload",))


def adapter(tmp_path: Path) -> tuple[DiffusersFlux2KleinAdapter, FakePipeline]:
    model = tmp_path / "m"
    model.mkdir()
    instance = DiffusersFlux2KleinAdapter(model)
    instance.pipeline = FakePipeline()
    return instance, instance.pipeline


def test_loras_are_replaced_not_stacked(tmp_path):
    klein, pipe = adapter(tmp_path)
    klein.apply_loras([{"id": "a", "path": "/x/a.safetensors", "weight": 0.8}])
    assert pipe.calls == [("load", "/x", "a.safetensors", "lora0"), ("set", ("lora0",), (0.8,))]
    pipe.calls.clear()
    klein.apply_loras([{"id": "a", "path": "/x/a.safetensors", "weight": 0.8}])
    assert pipe.calls == []  # 同じ指定は載せ直さない
    klein.apply_loras([])
    assert pipe.calls == [("unload",)]  # 空の指定で外れる
    assert klein._applied_loras == []
