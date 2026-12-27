import json

import numpy as np
import pytest
import soundfile as sf

from saidkeep.voz import historico as H
from saidkeep.voz.batch import BatchJob, load_list
from saidkeep.voz.profiles import ProfileStore


@pytest.fixture
def data(tmp_path):
    sf.write(str(tmp_path / "m.wav"), np.zeros(24000, dtype="float32"), 24000)
    store = ProfileStore(tmp_path / "perfis")
    store.create("Eu", tmp_path / "m.wav", consent=True)
    falas = tmp_path / "falas"
    falas.mkdir()
    for n in ("a", "b"):
        (falas / f"{n}.wav").write_bytes(n.encode())
        (falas / f"{n}.json").write_text(json.dumps({"text": "Olá, coração!", "engine": "qwen3", "style": "Animado", "duration_s": 1.5}))
    lst = tmp_path / "l.json"
    lst.write_text(json.dumps({"nome": "jogo", "falas": [{"arquivo": "oi", "texto": "Oi!"}, {"arquivo": "vai", "texto": "Vai!"}]}))
    job = BatchJob(load_list(lst), store, "eu", "teste", tmp_path / "lotes" / "jogo_eu_teste")
    job.run(job.pending(), lambda *a: None)
    return tmp_path, job


def test_lists_copies_without_overwriting(data):
    root, _ = data
    single, batch = H.load(root / "falas", root / "lotes")
    assert len(single.items) == 2 and single.items[0].style == "Animado" and batch.name == "Lote jogo"
    out = root / "saida"
    out.mkdir()
    names = [p.name for p in H.copy_to(single.items + batch.items[:1], out)]
    assert names == ["ola-coracao.wav", "ola-coracao-2.wav", "oi.ogg"]
    assert H.load(root / "nada", root / "nada") == []


def test_delete_goes_to_trash_and_batch_item_becomes_pending(data):
    root, job = data
    trashed = []

    def trash(p):
        trashed.append(p.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
        __import__("pathlib").Path(p).unlink()
    single, batch = H.load(root / "falas", root / "lotes")
    H.delete([next(s for s in single.items if s.path.stem == "a"), batch.items[0]], trash)
    assert sorted(trashed) == ["a.json", "a.wav", "oi.ogg"]
    again = BatchJob(job.batch, job.store, "eu", "teste", job.out)
    assert [i.file for i in again.pending()] == ["oi"]
    assert [len(g.items) for g in H.load(root / "falas", root / "lotes")] == [1, 1]
