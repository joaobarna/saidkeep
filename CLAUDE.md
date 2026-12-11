# SaidKeep

App de Windows que transcreve reuniões localmente (Whisper) e leva a transcrição para o Claude. Antes se chamava JB - Jot Brief.

## Regras
- Nunca fazer push na `main` sem confirmação explícita. Push na `main` dispara release.
- Repo no GitHub: `joaobarna/saidkeep` (antes `jotbrief`; o nome antigo redireciona).
- Esta VM só edita código e roda testes leves. Build do instalador, GUI, áudio (WASAPI) e Whisper rodam só no PC Windows.
- Testes na VM: `./dev/test-vm.sh` (esperado: 119 passed).

## Legado: NÃO renomear nem "corrigir"
- `src/jotbrief/` (shim de compatibilidade para versões antigas instaladas).
- `_OLD_CONFIG_PATH` em `src/saidkeep/config.py` (migra a config do nome anterior).
- Referências a `jotbrief` em `update.py` e em `tests/test_rename_compat.py`.
- `changelog.json`: texto histórico, não editar itens antigos.

## Gerados e ignorados pelo Git
`*.spec`, `build/`, `dist/`, `__pycache__/`.

## Stand by (VM 101)
Esta thread é parada automaticamente depois de 24 h sem mensagem do João (para economizar RAM do servidor). **No final da resposta final de cada turno** (não nas mensagens intermediárias entre ferramentas, e não em confirmações de uma linha), acrescente exatamente este aviso, com o bloco de código, para o João copiar e colar na thread [SERVER] se a thread estiver parada quando ele voltar:

💤 Se eu ficar 24 h parada, para me acordar cole no [SERVER]:
```
acorda o saidkeep
```
