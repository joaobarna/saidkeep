import json
import zipfile

import numpy as np
import pytest
import soundfile as sf

from saidkeep.voz import batch as B
from saidkeep.voz.engines import Cancelled
from saidkeep.voz.profiles import ProfileStore


@pytest.fixture
def store(tmp_path):
    sf.write(str(tmp_path / "m.wav"), np.zeros(24000, dtype="float32"), 24000)
    s = ProfileStore(tmp_path / "perfis")
    s.create("Eu", tmp_path / "m.wav", consent=True)
    return s


def write(tmp_path, falas, **kw):
    p = tmp_path / "lista.json"
    p.write_text(json.dumps({"nome": "jogo", "falas": falas, **kw}, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.mark.parametrize("name", ["../fora", "a/b", "a\\b", "C:x", "", "con", ".oculto"])
def test_list_rejects_unsafe_names(tmp_path, name):
    with pytest.raises(ValueError):
        B.load_list(write(tmp_path, [{"arquivo": name, "texto": "Oi"}]))


def test_list_rejects_duplicates_and_empty(tmp_path):
    for falas in ([], [{"arquivo": "a", "texto": " "}], [{"arquivo": "a", "texto": "x"}, {"arquivo": "A.ogg", "texto": "y"}]):
        with pytest.raises(ValueError):
            B.load_list(write(tmp_path, falas))


def test_batch_resumes_and_redoes_changed_text(tmp_path, store):
    falas = [{"arquivo": "oi-arthur.ogg", "texto": "Oi, Arthur!"}, {"arquivo": "vai", "texto": "Vai!"}]
    out, seen = tmp_path / "out", []
    job = B.BatchJob(B.load_list(write(tmp_path, falas)), store, "eu", "teste", out)
    assert job.run(job.pending(), lambda it, info, err: seen.append((it.file, err))) == 0
    assert seen == [("oi-arthur", ""), ("vai", "")] and sf.info(str(out / "vai.ogg")).samplerate == 24000
    falas[1]["texto"] = "Vamos!"
    again = B.BatchJob(B.load_list(write(tmp_path, falas)), store, "eu", "teste", out)
    assert [i.file for i in again.pending()] == ["vai"]
    assert again.export_zip(tmp_path / "p.zip") == 1
    assert set(zipfile.ZipFile(tmp_path / "p.zip").namelist()) == {"oi-arthur.ogg", "lote.json"}


def test_one_failure_goes_on_three_stop_and_cancel(tmp_path, store, monkeypatch):
    falas = [{"arquivo": f"f{i}", "texto": "ruim" if i in (0, 2, 3, 4) else "bom"} for i in range(6)]
    job = B.BatchJob(B.load_list(write(tmp_path, falas)), store, "eu", "teste", tmp_path / "out")
    real = B.speak

    def flaky(e, p, r, text, lang):
        if text == "ruim":
            raise RuntimeError("falhou")
        return real(e, p, r, text, lang)
    monkeypatch.setattr(B, "speak", flaky)
    seen = []
    with pytest.raises(RuntimeError):
        job.run(job.pending(), lambda it, info, err: seen.append(it.file))
    assert seen == ["f0", "f1", "f2", "f3", "f4"] and job.info(job.batch.items[1])
    with pytest.raises(Cancelled):
        job.run(job.pending(), lambda *a: None, lambda: True)


def test_styles_pick_the_take_and_can_be_mixed(tmp_path, store, monkeypatch):
    takes = store.root / "eu" / "tomadas"
    takes.mkdir()
    for n in ("01.wav", "03.wav"):
        (takes / n).write_bytes(b"x")
    (takes / "roteiro.json").write_text(json.dumps([{"file": "01.wav", "style": "Normal", "text": "n"},
                                                    {"file": "03.wav", "style": "Animado", "text": "a"}]), encoding="utf-8")
    assert store.styles("eu") == ["Normal", "Animado"] and store.reference("eu").text == "n"
    assert store.reference("eu", "animado").text == "a"
    with pytest.raises(ValueError):
        store.reference("eu", "Bravo")
    used, real = [], B.speak
    monkeypatch.setattr(B, "speak", lambda e, p, ref, *a: used.append(ref.text) or real(e, p, ref, *a))
    falas = [{"arquivo": "a", "texto": "Oi!"}, {"arquivo": "b", "texto": "Vai!"}]
    job = B.BatchJob(B.load_list(write(tmp_path, falas)), store, "eu", "teste", tmp_path / "out")
    job.run(job.pending(), lambda *a: None)
    job.style = "Animado"
    assert job.pending() == []                        # mudar o jeito não refaz sozinho o que já está pronto
    job.run(job.batch.items[1:], lambda *a: None)
    assert used == ["n", "n", "a"] and [job.info(i)["jeito"] for i in job.batch.items] == ["", "Animado"]
    job.style = "auto"                                # "Oi!" saiu no Normal e pede Animado; "Vai!" já está certo
    assert [i.file for i in job.pending()] == ["a"]
    job.run(job.pending(), lambda *a: None)
    assert job.pending() == [] and job.info(job.batch.items[0])["jeito"] == "Animado"
    job.style = "Normal"
    job.run(job.batch.items[:1], lambda *a: None, chosen=True)
    job.style = "auto"
    assert job.pending() == []                        # o que foi escolhido a dedo não volta para o automático


@pytest.mark.parametrize("text,style", [
    ("Vai!", "Animado"), ("Parabéns, Arthur! Você chegou!", "Animado"), ("Quem vai jogar?", "Perguntas"), ("Onde está...", "Perguntas"),
    ("Escolha o carro e a cor, e aperte o botão verde.", "Explicando"), ("Quem foi? Olhe as pistas e toque no amigo!", "Explicando"),
    ("O gavião ganhou! Vamos jogar de novo?", "Animado"), ("Cobra a gente não pega! Fica longe e chama um adulto.", "Explicando"),
    ("Era uma vez um ratinho. Ele não queria dormir.", "História"), ("Durma bem, meu filho.", "Baixinho"),
    ("Hoje foi um dia lindo.", "Normal")])
def test_detect_style(text, style):
    from saidkeep.voz.estilo import detect, resolve
    assert detect(text) == style and resolve("auto", text, ["Normal"]) == "Normal" and resolve("auto", text, []) == ""


def test_trim_and_suspicious():
    x = np.concatenate([np.zeros(24000), 0.5 * np.sin(np.arange(24000) / 10), np.zeros(24000)])
    assert 24000 <= len(B.trim(x, 24000)) <= 24000 + 2 * 960 + 2
    assert not B.suspicious("Oi, Arthur!", 1.0) and B.suspicious("Vai!", 6.0) and B.suspicious("uma frase bem comprida " * 5, 1.0)
