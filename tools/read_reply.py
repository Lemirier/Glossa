"""Speak a desktop reply locally with the Mandarin Hu Tao voice from hoyoTTS."""
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def passages(text):
    limit = 80
    for line in text.splitlines():
        line = line.strip()
        while line:
            size = limit
            if len(line) > limit:
                # Keep neighboring short sentences in the same BERT context.
                for delimiters in ("。！？!?；;", "，、,：: "):
                    boundary = max(line.rfind(mark, 0, limit) for mark in delimiters)
                    if boundary >= 0:
                        size = boundary + 1
                        break
            block, line = line[:size], line[size:]
            if re.search(r"[\u4e00-\u9fa50-9]", block):
                yield block


class MandarinVoice:
    def __init__(self, bundle):
        sys.path[:0] = [str(bundle / "upstream"), str(bundle / "deps")]
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                          TOKENIZERS_PARALLELISM="false", HF_HUB_DISABLE_PROGRESS_BARS="1")
        import torch
        from transformers import AutoModelForMaskedLM, AutoTokenizer
        from models import SynthesizerTrn
        from text.symbols import symbols

        torch.set_num_threads(min(6, os.cpu_count() or 1))
        torch.set_num_interop_threads(1)
        config = json.loads((bundle / "config.json").read_text(encoding="utf-8"))
        data = config["data"]
        self.rate = data["sampling_rate"]
        self.speaker = torch.tensor([data["spk2id"]["胡桃"]])
        self.add_blank = data["add_blank"]
        self.net = SynthesizerTrn(
            len(symbols), data["filter_length"] // 2 + 1,
            config["train"]["segment_size"] // data["hop_length"],
            n_speakers=data["n_speakers"], **config["model"],
        ).eval()
        checkpoint = torch.load(bundle / "G_78000.pth", map_location="cpu", weights_only=True)
        self.net.load_state_dict(checkpoint["model"])
        del checkpoint
        self.tokenizer = AutoTokenizer.from_pretrained(bundle / "bert", local_files_only=True)
        self.bert = AutoModelForMaskedLM.from_pretrained(bundle / "bert", local_files_only=True).eval()

    def generate(self, text, path, *, first=False):
        import numpy as np
        import soundfile
        import torch
        from commons import intersperse
        from text import cleaned_text_to_sequence
        from text.cleaner import clean_text

        # The upstream number normalizer has a maximum integer length.
        text = re.sub(r"[0-9]{16,}", lambda m: m[0].translate(
            str.maketrans("0123456789", "零一二三四五六七八九")), text)
        normalized, phones, tones, counts = clean_text(text, "ZH")
        phones, tones, languages = cleaned_text_to_sequence(phones, tones, "ZH")
        if self.add_blank:
            phones, tones, languages = (intersperse(x, 0) for x in (phones, tones, languages))
            counts = [n * 2 for n in counts]
            counts[0] += 1
        with torch.inference_mode():
            inputs = self.tokenizer(normalized, return_tensors="pt")
            hidden = self.bert.base_model(**inputs, output_hidden_states=True).hidden_states[-3][0]
            features = torch.repeat_interleave(hidden, torch.tensor(counts), dim=0).T.unsqueeze(0)
            audio = self.net.infer(
                torch.tensor([phones]), torch.tensor([len(phones)]), self.speaker,
                torch.tensor([tones]), torch.tensor([languages]), features,
                sdp_ratio=0.18, noise_scale=0.55, noise_scale_w=0.55, length_scale=1.07,
            )[0][0, 0].cpu().numpy()
        if first:
            # Allow a sleeping output device to open before the first consonant.
            audio = np.pad(audio, (round(self.rate * 0.55), 0))
        soundfile.write(path, audio, self.rate, subtype="PCM_16")


def main():
    import sounddevice
    import soundfile

    bundle, scratch = map(Path, sys.argv[1:])
    text = sys.stdin.buffer.read().decode("utf-8")
    # A desktop already open before the new voice was installed passes the
    # original bundle path. Read the selection for each click in the worker.
    trained = bundle.parent / "m5-voice"
    if (trained / "enabled").is_file():
        sys.path.insert(0, str(trained))
        from m5_glossa_engine import Voice
        voice = Voice(trained)
    else:
        voice = MandarinVoice(bundle.parent / "hoyotts")
    playing = None
    with sounddevice.OutputStream(samplerate=voice.rate, channels=1, dtype="float32") as stream, \
            ThreadPoolExecutor(max_workers=1) as player:
        for i, block in enumerate(passages(text)):
            path = scratch / f"reply-{i % 2}.wav"
            voice.generate(block, path, first=i == 0)
            audio, _ = soundfile.read(path, dtype="float32")
            if playing is not None:
                playing.result()
            playing = player.submit(stream.write, audio)
        if playing is not None:
            playing.result()


if __name__ == "__main__":
    main()
