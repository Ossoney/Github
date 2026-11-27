"""
Puerta de Verificación Anti-Regresión (verifier.py).
Compara el estado ANTES vs DESPUÉS usando audit_single_epub sobre el archivo temporal
normalizado antes de permitir cualquier escritura en disco.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple

from audit_modules.epub_checks import audit_single_epub
from audit_modules.rules import RULES_BY_CODE, SEVERITY_CRITICAL, SEVERITY_HIGH


def _count_by_sev(issues: List[Dict[str, str]], target_sev: str) -> int:
    return sum(
        1 for i in issues
        if i["code"] in RULES_BY_CODE and RULES_BY_CODE[i["code"]].severity == target_sev
    )


def verify_normalized_epub(
    pre_audit: Dict[str, Any],
    candidate_path: Path,
    config: Dict[str, Any],
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Audita el EPUB candidato y decide si pasa la puerta de calidad.
    Retorna: (passed, reason, post_audit_dict)
    """
    post_audit = audit_single_epub(str(candidate_path), config)

    pre_issues = pre_audit.get("issues", [])
    post_issues = post_audit.get("issues", [])

    # 1. Jamás aceptar un fallo CRÍTICO nuevo
    pre_crit = _count_by_sev(pre_issues, SEVERITY_CRITICAL)
    post_crit = _count_by_sev(post_issues, SEVERITY_CRITICAL)
    if post_crit > pre_crit:
        new_c = [i["code"] for i in post_issues if RULES_BY_CODE.get(i["code"]) and RULES_BY_CODE[i["code"]].severity == SEVERITY_CRITICAL]
        return False, f"Regresión CRÍTICA detectada: {new_c}", post_audit

    # 2. No aceptar aumento de fallos ALTO
    pre_high = _count_by_sev(pre_issues, SEVERITY_HIGH)
    post_high = _count_by_sev(post_issues, SEVERITY_HIGH)
    if post_high > pre_high:
        pre_codes = {i["code"] for i in pre_issues}
        new_h = [
            i["code"] for i in post_issues
            if i["code"] not in pre_codes and RULES_BY_CODE.get(i["code"]) and RULES_BY_CODE[i["code"]].severity == SEVERITY_HIGH
        ]
        return False, f"Aumento de fallos ALTO: {new_h}", post_audit

    # 3. Garantizar que no se perdió texto del libro (>10% en libros con >=300 palabras),
    #    salvo que se hayan eliminado capítulos duplicados idénticos (TXT-011)
    pre_codes_set = {i["code"] for i in pre_issues}
    post_codes_set = {i["code"] for i in post_issues}
    removed_dup_chapters = ("TXT-011" in pre_codes_set) and ("TXT-011" not in post_codes_set)
    pre_words = int(pre_audit.get("meta", {}).get("word_count_est", 0))
    post_words = int(post_audit.get("meta", {}).get("word_count_est", 0))
    if not removed_dup_chapters and pre_words >= 300 and post_words < int(pre_words * 0.90):
        return False, f"Pérdida inesperada de texto ({pre_words} -> {post_words} palabras)", post_audit

    return True, "OK", post_audit
