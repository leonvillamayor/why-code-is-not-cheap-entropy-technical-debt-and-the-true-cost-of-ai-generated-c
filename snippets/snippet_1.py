"""
Ubiquitous Language & Bounded Contexts for AI Coding Agents.

Este módulo ilustra cómo evitar el segundo modo de fallo de Karpathy:
que el agente "alucine" conceptos divergentes del dominio (p. ej. inventar
"orden" cuando nuestro bounded context es "Position" / "Portfolio").

Estrategia:
    1. docs/ubiquitous-language.md  -> vocabulario compartido (Source of Truth).
    2. portfolio_glossary.py        -> carga tipada del glossary.
    3. portfolio_spec.py            -> contrato del bounded context.
    4. build_agent_prompt()         -> inyecta SOLO el contexto relevante.

Pensado para un artículo sobre el coste real del código AI-generated.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import json
import re
from typing import Final


# ---------------------------------------------------------------------------
# 1. Ubiquitous Language: el "AGENTS.md" / glossary del bounded context.
#    En un proyecto real esto vive en docs/ubiquitous-language.md y se
#    versiona junto al código. Aquí lo simulamos con un string constante
#    para que el ejemplo sea autocontenido.
# ---------------------------------------------------------------------------

UBIQUITOUS_LANGUAGE_MD: Final[str] = """
# Ubiquitous Language — Bounded Context: Portfolio Positions

> Este glossary es la **fuente de verdad** para humanos y agentes.
> Cualquier término fuera de aquí requiere un ADR antes de usarse.

## Core entities
- **Portfolio**: colección de posiciones belonging to one tenant.
- **Position**: holding of a single instrument inside a portfolio.
  - `quantity`: número de unidades (Decimal, nunca float).
  - `average_cost`: precio medio de adquisición.
  - `market_value`: quantity * last_price, recalculado por el Pricer.
- **Instrument**: activo financiero identificable por ISIN.
- **Tenant**: cliente institucional que owns portfolios.

## Forbidden terms (no usar en este bounded context)
- **Order**: pertenece al bounded context `Trading` (otro microservicio).
- **Trade**: igual, no aparece en `Portfolio`.
- **User**: aquí decimos siempre **Tenant**.

## Aggregates
- El aggregate root es **Portfolio**. Position es una entity dentro.
- Las invariantes se validan en el Portfolio, no en la Position suelta.

## API style
- Endpoints en kebab-case, recursos en plural:
  `GET /portfolios/{portfolio_id}/positions`
- Errores con `application/problem+json` (RFC 9457).
"""


# ---------------------------------------------------------------------------
# 2. Parser minimalista: de Markdown a un Glossary tipado.
#    En producción usaríais un parser real (mistune, marko) o AST sobre
#    los bloques del glossary. Aquí basta regex para mantener self-contained.
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class GlossaryEntry:
    term: str
    definition: str
    forbidden: bool = False


@dataclass(frozen=True, slots=True)
class Glossary:
    context_name: str
    entries: tuple[GlossaryEntry, ...]

    def terms(self, *, include_forbidden: bool = True) -> tuple[str, ...]:
        return tuple(
            e.term for e in self.entries if include_forbidden or not e.forbidden
        )

    def forbidden_block(self) -> str:
        forbidden = [e for e in self.entries if e.forbidden]
        if not forbidden:
            return ""
        lines = ["# DO NOT USE these terms in this bounded context:"]
        lines.extend(f"- **{e.term}**: {e.definition}" for e in forbidden)
        return "\n".join(lines)


def parse_glossary(md: str) -> Glossary:
    """Extrae términos y definiciones del Markdown de ubiquitous language."""
    # Cabecera: '# Ubiquitous Language — Bounded Context: <name>'
    header_match = re.search(
        r"#\s+Ubiquitous Language\s+—\s+Bounded Context:\s*(.+)",
        md,
        flags=re.IGNORECASE,
    )
    if not header_match:
        raise ValueError("Glossary markdown missing required header.")
    context_name = header_match.group(1).strip()

    entries: list[GlossaryEntry] = []
    current_section_is_forbidden = False

    for line in md.splitlines():
        line = line.rstrip()
        if line.startswith("## Forbidden terms"):
            current_section_is_forbidden = True
            continue
        if line.startswith("## "):
            current_section_is_forbidden = False
            continue
        # Definiciones: "- **Term**: definition."
        m = re.match(r"-\s+\*\*(.+?)\*\*:\s+(.+)", line)
        if m:
            entries.append(
                GlossaryEntry(
                    term=m.group(1).strip(),
                    definition=m.group(2).strip(),
                    forbidden=current_section_is_forbidden,
                )
            )

    return Glossary(context_name=context_name, entries=tuple(entries))


# ---------------------------------------------------------------------------
# 3. Spec del bounded context: lo que el agente debe implementar.
#    Este sería el "spec-to-code" del que habla Compound Engineering.
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class EndpointSpec:
    method: str
    path: str
    description: str
    response_entity: str  # término del glossary que devuelve


PORTFOLIO_SPEC: Final[tuple[EndpointSpec, ...]] = (
    EndpointSpec(
        method="GET",
        path="/portfolios/{portfolio_id}/positions",
        description="Lista las positions del portfolio indicado.",
        response_entity="Position",
    ),
    EndpointSpec(
        method="POST",
        path="/portfolios/{portfolio_id}/positions",
        description="Añade una nueva position al portfolio.",
        response_entity="Position",
    ),
)


# ---------------------------------------------------------------------------
# 4. Construcción del system prompt: sólo el contexto relevante,
#    sin "context bleed" desde otros bounded contexts.
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class AgentPromptContext:
    glossary: Glossary
    spec: tuple[EndpointSpec, ...] = field(default_factory=tuple)


def build_agent_prompt(ctx: AgentPromptContext) -> str:
    """Genera un system prompt alineado con el lenguaje ubicuo.

    El prompt contiene:
      - Nombre del bounded context (ancla semántica).
      - Términos permitidos (vocabulario positivo).
      - Términos prohibidos (barrera contra alucinaciones de otros contextos).
      - Contrato de la API que el agente debe implementar.
    """
    allowed = "\n".join(
        f"- **{e.term}**: {e.definition}"
        for e in ctx.glossary.entries
        if not e.forbidden
    )
    forbidden = ctx.glossary.forbidden_block()
    endpoints = "\n".join(
        f"- `{ep.method} {ep.path}` -> {ep.response_entity}: {ep.description}"
        for ep in ctx.spec
    )

    return f"""You are coding inside the bounded context: **{ctx.glossary.context_name}**.

# Allowed vocabulary (use these exact terms)
{allowed}

{forbidden}

# API contract you MUST implement
{endpoints}

# Rules
- Never invent entities that are not in the allowed vocabulary.
- If you need a new concept, write an ADR first; do not ship code.
- Numeric fields in this context are `decimal.Decimal`, never `float`.
"""


# ---------------------------------------------------------------------------
# 5. Demo end-to-end: cargar glossary, validar coherencia, emitir prompt.
# ---------------------------------------------------------------------------

def validate_terms(spec: tuple[EndpointSpec, ...], glossary: Glossary) -> None:
    """Garantiza que el spec no referencia términos prohibidos."""
    forbidden = {e.term for e in glossary.entries if e.forbidden}
    for endpoint in spec:
        if endpoint.response_entity in forbidden:
            raise ValueError(
                f"Spec references forbidden term '{endpoint.response_entity}' "
                f"in {endpoint.method} {endpoint.path}"
            )


def render_glossary_json(glossary: Glossary) -> str:
    """Útil para alimentar herramientas que esperan JSON estructurado."""
    payload = {
        "bounded_context": glossary.context_name,
        "terms": [
            {
                "term": e.term,
                "definition": e.definition,
                "forbidden": e.forbidden,
            }
            for e in glossary.entries
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def main() -> None:
    # 1) Cargar ubiquitous language desde el archivo versionado.
    #    En un repo real: glossary_path = Path("docs/ubiquitous-language.md")
    glossary = parse_glossary(UBIQUITOUS_LANGUAGE_MD)

    # 2) Validar que el spec es coherente con el glossary.
    validate_terms(PORTFOLIO_SPEC, glossary)

    # 3) Construir el prompt que verá el agente.
    ctx = AgentPromptContext(glossary=glossary, spec=PORTFOLIO_SPEC)
    prompt = build_agent_prompt(ctx)

    # 4) Persistir artefactos útiles para el workflow con el agente.
    artifacts_dir = Path("./.agent_artifacts")
    artifacts_dir.mkdir(exist_ok=True)
    (artifacts_dir / "system_prompt.md").write_text(prompt, encoding="utf-8")
    (artifacts_dir / "glossary.json").write_text(
        render_glossary_json(glossary), encoding="utf-8"
    )

    print(f"Glossary loaded for bounded context: {glossary.context_name!r}")
    print(f"Allowed terms: {glossary.terms(include_forbidden=False)}")
    print(f"Forbidden terms: {glossary.terms() and tuple(e.term for e in glossary.entries if e.forbidden)}")
    print(f"Prompt written to {artifacts_dir / 'system_prompt.md'}")


if __name__ == "__main__":
    main()