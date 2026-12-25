"""Processo que roda UM motor de voz, dentro do ambiente Python do próprio motor (não importa nada do SaidKeep).

Uso: python -I worker.py <qwen3|chatterbox> [--baixar]
Conversa por linhas JSON. Entra: {"id", "text", "ref_audio", "ref_text", "language", "out"}. Sai: {"id", "ok", ...}.
A primeira linha de saída é {"ready": true, ...}. Fecha quando a entrada fecha (o app saiu). Avisos vão para o stderr.
"""
import json
import os
import sys

# revisões fixas dos modelos: o que foi conferido é o que se baixa
QWEN = (os.environ.get("SAIDKEEP_QWEN_MODEL") or "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        os.environ.get("SAIDKEEP_QWEN_REV") or "fd4b254389122332181a7c3db7f27e918eec64e3")
CHATTERBOX = ("ResembleAI/chatterbox", "5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18")
CHATTERBOX_PTBR = ("ResembleAI/Chatterbox-Multilingual-pt-br", "b3952f18bc2eaa72b9bd7c17d2c4653bcad4770d")
LANGS = {"qwen3": {"pt": "Portuguese", "en": "English"}, "chatterbox": {"pt": "pt"}}


def fetch(name):
    """Baixa os modelos (ou acha os já baixados) e devolve as pastas."""
    from huggingface_hub import snapshot_download
    if name == "qwen3":
        return [snapshot_download(QWEN[0], revision=QWEN[1])]
    return [snapshot_download(CHATTERBOX[0], revision=CHATTERBOX[1],
                              allow_patterns=["ve.pt", "grapheme_mtl_merged_expanded_v1.json", "Cangjie5_TC.json"]),
            snapshot_download(CHATTERBOX_PTBR[0], revision=CHATTERBOX_PTBR[1],
                              allow_patterns=["t3_pt_br.safetensors", "s3gen_v3.safetensors"])]


class Qwen3:
    def __init__(self, device):
        import torch
        from qwen_tts import Qwen3TTSModel
        self.model = Qwen3TTSModel.from_pretrained(fetch("qwen3")[0], device_map="cuda:0" if device == "cuda" else "cpu",
                                                   # sem placa, bfloat16 é emulado e fica dezenas de vezes mais lento
                                                   dtype=torch.bfloat16 if device == "cuda" else torch.float32,
                                                   attn_implementation="sdpa")
        self._ref, self._prompt = None, None

    def speak(self, text, ref_audio, ref_text, language):
        if self._ref != (ref_audio, ref_text):  # o molde só é analisado uma vez
            self._prompt = self.model.create_voice_clone_prompt(ref_audio=ref_audio, ref_text=ref_text or None,
                                                                x_vector_only_mode=not ref_text)
            self._ref = (ref_audio, ref_text)
        # teto de duração: sem ele, uma geração que não se encerra fala sem parar (12 blocos por segundo)
        limit = int(12.5 * (6 + len(text) * 0.2))
        wavs, sr = self.model.generate_voice_clone(text=text, language=language, voice_clone_prompt=self._prompt,
                                                   max_new_tokens=limit)
        return wavs[0], sr


class Chatterbox:
    """Chatterbox Multilingual V3 com o modelo dedicado ao português do Brasil."""

    def __init__(self, device):
        from pathlib import Path

        import torch
        from chatterbox.models.s3gen import S3Gen
        from chatterbox.models.t3 import T3
        from chatterbox.models.t3.modules.t3_config import T3Config
        from chatterbox.models.tokenizers import MTLTokenizer
        from chatterbox.models.voice_encoder import VoiceEncoder
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        from safetensors.torch import load_file

        base, ptbr = map(Path, fetch("chatterbox"))
        ve = VoiceEncoder()
        ve.load_state_dict(torch.load(base / "ve.pt", map_location="cpu", weights_only=True))
        t3 = T3(T3Config.multilingual())
        t3.load_state_dict(load_file(str(ptbr / "t3_pt_br.safetensors")))
        s3gen = S3Gen()
        missing, unexpected = s3gen.load_state_dict(load_file(str(ptbr / "s3gen_v3.safetensors")), strict=False)
        if unexpected or set(missing) - {"tokenizer._mel_filters", "tokenizer.window"}:  # estes o código calcula sozinho
            raise RuntimeError(f"modelo incompatível com o pacote: faltam {missing}, sobram {unexpected}")
        self.model = ChatterboxMultilingualTTS(t3.to(device).eval(), s3gen.to(device).eval(), ve.to(device).eval(),
                                               MTLTokenizer(str(base / "grapheme_mtl_merged_expanded_v1.json")), device)
        self._ref = None

    def speak(self, text, ref_audio, ref_text, language):
        if self._ref != ref_audio:
            self.model.prepare_conditionals(ref_audio)
            self._ref = ref_audio
        wav = self.model.generate(text, language_id=language)
        return wav.squeeze(0).detach().cpu().numpy(), self.model.sr


def main():
    name = sys.argv[1]
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # as bibliotecas imprimem à vontade: isso vai para o log, não para a conversa com o app
    sys.stdout = sys.stderr

    def say(obj):
        out.write(json.dumps(obj) + "\n")
        out.flush()

    try:
        if "--baixar" in sys.argv:
            fetch(name)
            if name == "chatterbox":  # o tokenizador busca este arquivo pela referência "main": deixa em cache agora
                from huggingface_hub import hf_hub_download
                hf_hub_download(CHATTERBOX[0], "Cangjie5_TC.json")
            say({"ready": True})
            return
        import soundfile as sf
        import torch
        device = "cuda" if torch.cuda.is_available() else "cpu"
        engine = {"qwen3": Qwen3, "chatterbox": Chatterbox}[name](device)
        say({"ready": True, "device": device})
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        say({"ready": False, "error": f"{type(e).__name__}: {e}"})
        return
    for line in sys.stdin.buffer:
        req = json.loads(line.decode("utf-8"))
        try:
            lang = LANGS[name].get(req["language"])
            if lang is None:
                raise ValueError(f"este motor não fala o idioma '{req['language']}' no SaidKeep")
            wav, sr = engine.speak(req["text"], req["ref_audio"], req["ref_text"], lang)
            sf.write(req["out"], wav, sr, subtype="FLOAT")
            say({"id": req["id"], "ok": True, "sample_rate": int(sr),
                 "vram_gb": round(torch.cuda.max_memory_allocated() / 1e9, 1) if device == "cuda" else 0})
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            say({"id": req["id"], "ok": False, "error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
