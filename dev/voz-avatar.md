# Módulo Voz Avatar (ideia aprovada em 25/12/2026, em construção no ramo `voz-avatar`)

Origem: conversa do João na sessão do ArtPlay. Ele usava um app pago em que lia um texto e o app usava a gravação de molde
para falar qualquer outra coisa. Quer isso no SaidKeep, com a própria voz, "rodando tudo dentro dele".

## O que o João decidiu
- O SaidKeep passa a ter dois módulos: **Transcrição** (o que existe hoje) e **Voz Avatar** (novo).
- A gravação do molde é feita dentro do SaidKeep, não em outro programa.
- A voz deve "ir aprendendo" com os áudios dele.

- A voz precisa servir para qualquer app (vídeo, jogo etc.), com saída num formato que todos aceitem.
- O gravador do molde tem qualidade própria, diferente da das reuniões.

## O que já existe no código
- Gravador: botão 🎙 na janela (`ui_voz.py`) e `voz/recorder.py`. Qualidades: 24 kHz/16 bits ou 48 kHz/24 bits.
- Perfil: `<dados>/voz/perfis/<id>/` com `molde.wav`, `perfil.json` e `tomadas/` (cada trecho + o texto lido).
- Saída: `wav` (padrão, 48 kHz), `wav24`, `wavf32`, `flac`, `ogg`, de 16 a 48 kHz, com um `.json` de início e fim de cada frase.
- Outros apps: `saidkeep voz falar` ou API local `saidkeep voz servir` (só 127.0.0.1, com token; veja `voz/server.py`).
- Motores (`voz/engines.py`, `voz/motores/`): Qwen3-TTS 1.7B (recomendado) e Chatterbox pt-BR. Só entram motores que falam português.
  Cada um é instalado pelo app num ambiente próprio, em `<dados>/voz/motores/<motor>/`, e roda em outro processo, um por vez.
  `motor.log`, nessa pasta, guarda os erros. O motor `teste` toca um tom, para integrar outros apps sem placa de vídeo.
- Versões dos pacotes travadas em `voz/motores/<motor>.txt`. Para refazer: `uv pip compile` com `--python-platform
  x86_64-pc-windows-msvc --python-version 3.11 --torch-backend cu126` (Qwen) ou `cu124` (Chatterbox); depois subir `lock_version`.
- Tela: 🎙 escolhe o motor, instala, gera a fala e compara os dois. Linha de comando: `saidkeep voz motores | instalar | falar`.
- Falta: testar no PC com a placa de vídeo; aprender com as falas das reuniões.

## Telas propostas (ele viu e concordou com a ideia geral: "algo assim")
1. **Gravar:** o roteiro aparece na tela, frase por frase; ouvir e regravar só a que errou; aviso de volume baixo e de ruído.
2. **Criar:** escrever um texto, gerar, ouvir e salvar o áudio.
3. **Aprender:** soma as falas dele das reuniões, mostra quantos minutos bons há e libera o treino quando houver o bastante.

## O que o projeto já tem e ajuda
- `audio.wav` estéreo: canal esquerdo = microfone. `transcricao.jsonl` traz texto e tempos (`t0`, `t1`, `source`), com `echo`
  e `recovered` para descartar falas ruins. É o par áudio + texto de que um treino precisa.
- `jobs.py` já roda trabalho pesado em outro processo; `runtime.py`/`cuda_setup.py` já cuidam de componentes baixados.

## Cuidados
- **Qualidade:** as reuniões são gravadas em 16 kHz. Servem para o treino; o molde precisa de gravação própria, em taxa maior
  (24 kHz ou mais), sem passar pelo `StereoRecorder` das reuniões.
- **Peso:** o app não leva PyTorch (`build.ps1` exclui `torch`) e os motores de voz provavelmente precisam dele. Proposta: ambiente
  à parte, baixado só ao abrir o módulo, rodando em outro processo.
- **Placa de vídeo:** não gerar nem treinar durante uma gravação de reunião.
- **Só a voz do próprio usuário:** usar apenas o canal do microfone, com confirmação de que a voz é da pessoa. O app é distribuído
  e grava terceiros; não oferecer clonagem de quem participa da reunião. Mesmo no canal do microfone, descartar trechos com eco
  ou outra pessoa por perto.
- **Voz e gravações são dados pessoais:** ficam na pasta de dados do app, fora do git.

## Motores (conferidos nas páginas oficiais em 25/12/2026)
| Motor | Português | Licença | Situação |
|---|---|---|---|
| Qwen3-TTS 1.7B (Alibaba) | um dos 10 idiomas | Apache 2.0 | ativo; recomendado |
| Chatterbox Multilingual V3 (Resemble AI) | modelo dedicado pt-BR | MIT | aposentado em ago/2026; põe marca-d'água inaudível |
| F5-TTS pt-BR | sim | CC-BY-NC | fora: não permite uso comercial |

Fontes: github.com/QwenLM/Qwen3-TTS · github.com/resemble-ai/chatterbox · huggingface.co/ResembleAI/Chatterbox-Multilingual-pt-br

O PC dele tem placa NVIDIA de 12 GB. Na VM só dá para escrever código e rodar testes leves.

## Ordem sugerida
1. Feito: módulo com Gravar e Criar, com os dois motores à escolha.
2. O João compara os dois no PC e escolhe.
3. Aprender com as reuniões (20 a 30 minutos bons é a meta de partida, a confirmar no teste).

## Ao começar
- Há trabalho não commitado de outra frente (`phone_import.py`, `inbox_sync.py`, `android/`, `__main__.py`): fazer o módulo em
  outro ramo, com `git worktree`, sem tocar nele.
- Push na `main` publica versão nova: só com o sim do João.

## Roteiro do molde (cerca de 2 minutos)
1. **Normal:** Hoje acordei cedo, fiz um café bem quente e abri a janela da cozinha. O dia estava claro, com um ventinho gostoso, e dava para ouvir os passarinhos no telhado do vizinho. Gosto dessas manhãs tranquilas, quando ninguém tem pressa e a casa ainda está quieta.
2. **Explicando:** Para montar o brinquedo, primeiro separe as peças grandes das pequenas. Depois, encaixe as quatro rodas, aperte os parafusos e confira se tudo gira direito. Se alguma coisa travar, não force: volte um passo e tente de novo. São vinte e três peças, e o trabalho leva mais ou menos quinze minutos.
3. **Animado:** Olha só quem chegou! Que surpresa boa! Você viu o tamanho daquele caminhão? Ele passou na lama, pulou a rampa e quase voou! Vamos lá, mais uma vez: um, dois, três e já! Uau, conseguimos!
4. **Perguntas:** Você já escovou os dentes? Onde será que o cachorrinho escondeu a bolinha? E se a gente fizesse um bolo de chocolate hoje à tarde? Quem quer ajudar a mexer a massa?
5. **História:** Era uma vez um ratinho chamado Jujuba, que morava embaixo de uma velha ponte de madeira. Toda noite, quando a lua aparecia, ele subia no galho mais alto da mangueira e contava as estrelas. Uma noite, porém, faltou uma. Jujuba coçou a orelha, olhou para o chão e viu um brilho entre as folhas. Era a estrelinha, encolhida de frio. Com muito carinho, ele a enrolou num lenço vermelho e esperou o vento certo para devolvê-la ao céu.
6. **Baixinho:** Agora feche os olhos e respire bem fundo. O dia foi longo, cheio de risadas e invenções. Amanhã tem mais. Durma bem.
