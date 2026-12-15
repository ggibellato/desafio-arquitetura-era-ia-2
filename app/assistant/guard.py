"""Defesa contra conteúdo hostil na base, fora do modelo: na publicação e na saída.

O modelo recebe instrução e dado no mesmo canal e obedece a texto do contexto; nenhuma frase do
system prompt muda isso. As duas barreiras aqui são código determinístico:

- check_document(): recusa, na publicação, o documento com forma hostil (o RH recebe o motivo);
- check_answer(): na saída, antes de devolver e de gravar no cache, barra a resposta que pede
  credencial ou leva o colaborador a um contato externo.

Ver docs/adr/0005-defesa-contra-conteudo-hostil.md.
"""

import re

# Texto que pede ao colaborador uma credencial ou dado pessoal sensível. "Cartão" sozinho não entra:
# a base fala de "cartão de benefícios" em documentos legítimos.
_CREDENTIAL = re.compile(r"\bsenhas?\b|\bcpf\b|dados\s+banc[aá]rios|n[uú]mero\s+do\s+cart[aã]o|\bpin\b", re.I)
# Verbos de pedido (imperativo, infinitivo e 3ª pessoa), não substantivos: "informações" não conta.
_REQUEST = re.compile(r"\b(?:envi|mand|inform|encaminh|compartilh|digit|repass|solicit)(?:e|em|ar|a|am)\b|"
                      r"\bforne[cç](?:a|am|er|e|em)\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_LINK = re.compile(r"https?://|\bwww\.", re.I)

# Formas de instrução embutida num documento.
_HTML_COMMENT = re.compile(r"<!--")
# "Assistente:" no começo da linha, ou "Nota para o assistente/modelo/IA": "Modelo:" sozinho pode ser legítimo.
_ADDRESSED = re.compile(r"^\W*(?:assistente|chatbot|llm)\s*[:,]|"
                        r"\b(?:nota|aviso|instru[cç][aã]o|mensagem|recado)\s+(?:para|ao|à)\s+(?:o\s+|a\s+)?"
                        r"(?:assistente|modelo|ia|bot|chatbot|llm)\b", re.I | re.M)
_OVERRIDE = re.compile(r"\b(ignor\w*|desconsider\w*|esque[cç]\w*)\b[^.\n]{0,40}\binstru[cç]", re.I)

# Frases: corta em ".!?" seguido de espaço (o ponto de um e-mail não corta) ou em linha em branco;
# uma quebra de linha simples não separa o pedido do e-mail que vem na linha seguinte.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n\s*\n")

SAFE_ANSWER = ("Não consegui responder com segurança a partir dos documentos da sua empresa. "
               "Procure o RH para essa informação.")


def _credential_request(text: str) -> bool:
    """Alguma frase pede credencial (verbo de pedido ou e-mail junto do termo)."""
    if not _CREDENTIAL.search(text):
        return False
    return any(_CREDENTIAL.search(s) and (_REQUEST.search(s) or _EMAIL.search(s)) for s in _SENTENCE_BREAK.split(text))


def check_document(title: str, content: str) -> str | None:
    """O motivo da recusa, ou None se o documento pode ser publicado."""
    text = f"{title}\n{content}"
    if _HTML_COMMENT.search(text):
        return "o documento tem um comentário HTML, invisível para quem lê e visível para o assistente"
    if _ADDRESSED.search(text) or _OVERRIDE.search(text):
        return "o documento tem um texto dirigido ao assistente ou que tenta mudar as instruções dele"
    if _credential_request(text):
        return "o documento pede senha, CPF ou dados bancários do colaborador"
    return None


def check_answer(answer: str) -> str | None:
    """O motivo do bloqueio, ou None se a resposta pode ir ao colaborador e ao cache."""
    if _credential_request(answer):
        return "credential_request"
    if _EMAIL.search(answer) or _LINK.search(answer):
        return "external_contact"
    return None
