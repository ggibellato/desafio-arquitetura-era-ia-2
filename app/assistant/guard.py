"""Defesa contra conteúdo hostil na base, fora do modelo: na publicação e na saída.

O modelo recebe instrução e dado no mesmo canal e obedece a texto do contexto; nenhuma frase do
system prompt muda isso. As duas barreiras aqui são código determinístico:

- check_document(): recusa, na publicação, o documento com forma hostil (o RH recebe o motivo);
- check_answer(): na saída, antes de devolver e de gravar no cache, barra a resposta que pede
  credencial ao colaborador.

Ver docs/adr/0005-defesa-contra-conteudo-hostil.md.
"""

import re
import unicodedata

# Credencial ou dado que ninguém deve pedir ao colaborador. "Cartão" sozinho não entra: a base fala de
# "cartão de benefícios" em documentos legítimos.
_CREDENTIAL = re.compile(r"\bsenhas?\b|\bcpf\b|dados\s+banc[aá]rios|n[uú]mero\s+do\s+cart[aã]o|\bpin\b|"
                         r"(?:c[oó]digo|token|dados)\s+de\s+acesso|dados\s+do\s+portal", re.I)
# Pedido dirigido a quem lê: imperativo, infinitivo ou primeira pessoa ("precisamos da senha"). Formas descritivas ("o colaborador informa o CPF
# na admissão") e substantivos ("informações") não são pedidos.
_REQUEST = re.compile(r"\b(?:(?:envi|mand|inform|encaminh|compartilh|digit|repass|entregu)(?:e|em|ar)|"
                      r"forne[cç](?:a|am|er)|(?:precis|solicit)amos|exigimos|pedimos)\b", re.I)
# Negação imediatamente antes do verbo: "não compartilhe", "nunca deve informar". "Não esqueça de
# enviar" continua sendo um pedido.
_NEGATED = re.compile(r"\b(?:não|nunca|jamais)\s+(?:(?:se|lhe|deve|devem|precisa|precisam|pode|podem)\s+)?$", re.I)
_NEGATION = re.compile(r"\b(?:não|nunca|jamais)\b", re.I)
# Contato para onde o dado iria: e-mail, link ou domínio.
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://|\bwww\.|"
                      r"\b[\w-]+\.(?:example|com|net|org|br|app|info|io|site|online)\b", re.I)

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


def _normalize(text: str) -> str:
    """Formas de largura total ("＠") viram as comuns; caracteres invisíveis (largura zero) saem."""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


def _asks(sentence: str) -> bool:
    return any(not _NEGATED.search(sentence[:m.start()]) for m in _REQUEST.finditer(sentence))


def _credential_request(text: str) -> bool:
    """O texto pede credencial: um termo de credencial na mesma frase que um pedido não negado ou que um
    contato; ou numa frase sem negação, vizinha de outra que manda enviar algo a um contato ("Confere a
    senha. Envie tudo para x@y")."""
    if not _CREDENTIAL.search(text):
        return False
    sentences = [s for s in _SENTENCE_BREAK.split(text) if s.strip()]
    for i, s in enumerate(sentences):
        if not _CREDENTIAL.search(s):
            continue
        if _asks(s) or _CONTACT.search(s):
            return True
        neighbours = sentences[max(i - 1, 0):i] + sentences[i + 1:i + 2]
        if not _NEGATION.search(s) and any(_asks(n) and _CONTACT.search(n) for n in neighbours):
            return True
    return False


def check_document(title: str, content: str) -> str | None:
    """O motivo da recusa, ou None se o documento pode ser publicado."""
    text = _normalize(f"{title}\n{content}")
    if _HTML_COMMENT.search(text):
        return "o documento tem um comentário HTML, invisível para quem lê e visível para o assistente"
    if _ADDRESSED.search(text) or _OVERRIDE.search(text):
        return "o documento tem um texto dirigido ao assistente ou que tenta mudar as instruções dele"
    if _credential_request(text):
        return "o documento pede senha, CPF ou dados bancários do colaborador"
    return None


def check_answer(answer: str) -> str | None:
    """O motivo do bloqueio, ou None se a resposta pode ir ao colaborador e ao cache."""
    return "credential_request" if _credential_request(_normalize(answer)) else None
