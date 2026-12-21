"""Só a sequência final de enqueues conta. /resume invalida órfãos antigos."""
import json
from datetime import datetime


def fila_presa(linhas_reversas, modificado, agora):
    if agora - modificado < 45:
        return []
    presos = []
    for linha in linhas_reversas:
        try:
            d = json.loads(linha)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") != "queue-operation":
            break
        if d.get("operation") != "enqueue":
            return []
        instante = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00"))
        if agora - instante.timestamp() < 45:
            return []
        presos.append(d)
    return presos
