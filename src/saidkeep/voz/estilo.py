"""Jeito de falar automático: escolhe, pela própria frase, qual trecho gravado do roteiro o motor imita.

São regras simples de português (pontuação e palavras), sem modelo nem internet: o resultado é previsível e aparece na tela
antes de gerar."""
from __future__ import annotations

import re

AUTO = "auto"

_BEDTIME = re.compile(r"\b(durma|dormir|boa noite|sonhe|feche os olh\w+|quietinho|baixinho)\b")
_STORY = re.compile(r"\b(era uma vez|certo dia|há muito tempo)\b")
_CHEER = re.compile(r"^(parabéns|viva|oba|uau|uhu|ui+|olha|muito bem|que|boing|surpresa|estrela|foguete|turbo|casa da festa)\b")
_ASK = re.compile(r"^(quem|qual|quais|onde|cadê|como|quando|quant[oa]s?|de quem|em qual|com quem|por que)\b")
_TEACH = re.compile(
    r"\b(toque|aperte|arraste|escolha|segure|solte|escute|use|passe|puxe|gire|esfregue|pule|siga|coloque|junte|pegue|bata|faça|"
    r"estoure|espere|compare|procure|desvie|olhe|pinte|ache|primeiro|adulto|assim ele|é só|jogue|tente|serve para)\b")
_STEP = re.compile(r"^(depois|agora|no fim|este é|esta é|aqui|para|se|quando|na sua vez|as peças)\b")
_NEAREST = {"Baixinho": ("História",), "História": ("Explicando",), "Perguntas": ("Animado",)}


def detect(text: str) -> str:
    t = " ".join(text.lower().split())
    parts = [p for p in re.split(r"(?<=[.!?…])\s+", t) if p]
    asks = sum(p.endswith("?") or bool(p.endswith(("...", "…")) and _ASK.match(p)) for p in parts)
    if _STORY.search(t):
        return "História"
    if _BEDTIME.search(t) and "?" not in t and not t.endswith("!"):
        return "Baixinho"
    if asks and asks == len(parts):
        return "Perguntas"
    if _CHEER.match(t) and "!" in t:
        return "Animado"
    if _TEACH.search(t):
        return "Explicando"
    if "!" in t:
        return "Animado"
    if asks:
        return "Perguntas"
    return "Explicando" if _STEP.match(t) else "Normal"


def resolve(style: str, text: str, recorded: list[str]) -> str:
    """O jeito que vale para esta frase. No automático, cai no mais próximo se a pessoa não gravou aquele trecho."""
    if style.casefold() != AUTO:
        return style
    want = detect(text)
    return next((s for s in (want, *_NEAREST.get(want, ()), "Normal") if s in recorded), recorded[0] if recorded else "")
