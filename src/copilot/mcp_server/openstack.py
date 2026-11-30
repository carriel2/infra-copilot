"""Visão da nuvem OpenStack por baixo do cluster: quota, VMs fora de ACTIVE, stacks com falha.

Ajuda a responder perguntas como "por que o nodegroup não escalou?", em que a causa
está na IaaS (quota cheia, porta não encontrada no Heat) e não no Kubernetes.
Usa uma application credential só de leitura (role `reader`) no clouds.yaml.
"""

from __future__ import annotations

from typing import Any


def _pct(used: float, limit: float) -> str:
    if limit is None or limit < 0:
        return f"{used} (sem limite)"
    flag = "  <-- CHEIO" if limit and used >= limit else ("  <-- acima de 80%" if limit and used / limit >= 0.8 else "")
    return f"{used}/{limit}{flag}"


def openstack_overview(conn: Any) -> str:
    lines: list[str] = []

    try:
        absolute = conn.compute.get_limits().absolute
        lines.append("Quota de compute:")
        lines.append(f"- instâncias: {_pct(absolute.instances_used, absolute.instances)}")
        lines.append(f"- vCPUs: {_pct(absolute.total_cores_used, absolute.total_cores)}")
        lines.append(f"- RAM (MB): {_pct(absolute.total_ram_used, absolute.total_ram)}")
    except Exception as exc:  # noqa: BLE001 - cada seção falha sozinha
        lines.append(f"Quota de compute indisponível: {exc}")

    try:
        quota = conn.network.get_quota(conn.current_project_id, details=True)
        lines.append("Quota de rede:")
        for key in ("floatingip", "port", "router", "security_group", "loadbalancer"):
            item = getattr(quota, key, None) or {}
            if isinstance(item, dict) and "limit" in item:
                lines.append(f"- {key}: {_pct(item.get('used', 0), item['limit'])}")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Quota de rede indisponível: {exc}")

    try:
        bad = [s for s in conn.compute.servers() if s.status != "ACTIVE"]
        lines.append(f"VMs fora de ACTIVE: {len(bad)}")
        for s in bad[:20]:
            fault = (s.fault or {}).get("message", "") if hasattr(s, "fault") else ""
            lines.append(f"- {s.name}: {s.status}" + (f" ({fault})" if fault else ""))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Lista de VMs indisponível: {exc}")

    try:
        failed = [st for st in conn.orchestration.stacks() if str(st.status).endswith("FAILED")]
        lines.append(f"Stacks do Heat com falha: {len(failed)}")
        for st in failed[:10]:
            lines.append(f"- {st.name}: {st.status}: {st.status_reason}")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Heat indisponível ou sem permissão: {exc}")

    return "\n".join(lines)


def connect(cloud: str) -> Any:
    import openstack  # import tardio: dependência opcional

    return openstack.connect(cloud=cloud)
