"""
Falhas nas fontes e nas cargas durante a simulação do mercado.

Um ``EventoFalha`` descreve, para uma microrrede (identificada pelo nome),
uma janela de tempo em que uma fonte perde capacidade ou uma carga muda
de demanda:

- Fontes ('Solar', 'Bateria', 'Diesel', 'Biogas', 'Concessionaria'):
  ``severidade`` é a fração da capacidade perdida (1.0 = falha total).
  * Solar: a geração disponível é multiplicada por (1 - severidade).
  * Bateria / Diesel / Biogás: a potência máxima é reduzida na mesma proporção
    (falha total = equipamento indisponível; a bateria também não recarrega).
  * Concessionária: apenas (1 - severidade) do déficit residual pode ser
    importado da rede (1.0 = apagão). O restante vira energia não suprida.
- Carga ('Carga'): ``variacao`` é a variação relativa da demanda na janela
  (-1.0 = carga desligada/perdida, +0.5 = 50 % acima do nominal).
  ``carga`` é o nome da carga afetada; ``None`` afeta a demanda total da MG.

As falhas ficam em ``ConfigAnalise.falhas``. Assim toda simulação feita com
essa configuração — inclusive as re-simulações dos otimizadores pós-dia —
enfrenta exatamente os mesmos eventos.
"""

from dataclasses import dataclass, asdict
from typing import Dict, Iterable, List, Optional

import numpy as np

from Tools.GerarCurvaCarga import Curva_carga

MINUTOS_DIA = 1440

ALVOS_FONTE = ["Solar", "Bateria", "Diesel", "Biogas", "Concessionaria"]
ALVO_CARGA = "Carga"
ALVOS = ALVOS_FONTE + [ALVO_CARGA]

ROTULOS_ALVO = {
    "Solar": "Solar",
    "Bateria": "Bateria",
    "Diesel": "Diesel",
    "Biogas": "Biogás",
    "Concessionaria": "Concessionária",
    "Carga": "Carga",
}
ALVO_POR_ROTULO = {v: k for k, v in ROTULOS_ALVO.items()}


@dataclass
class EventoFalha:
    microrrede: str                 # nome da MG (mg.nome, sem prefixo)
    alvo: str                       # um de ALVOS
    inicio: int                     # minuto de início (0-1439)
    fim: int                        # minuto de término (exclusivo, 1-1440)
    severidade: float = 1.0         # fontes: fração da capacidade perdida (0-1)
    variacao: float = -1.0          # carga: variação relativa da demanda (-1 = desligada)
    carga: Optional[str] = None     # carga: nome da carga afetada (None = demanda total)
    origem: str = "Manual"          # 'Manual' ou 'Aleatória'

    def __post_init__(self):
        if self.alvo not in ALVOS:
            raise ValueError(f"Alvo de falha inválido: {self.alvo!r}")
        self.inicio = int(max(0, min(MINUTOS_DIA, self.inicio)))
        self.fim = int(max(0, min(MINUTOS_DIA, self.fim)))
        self.severidade = float(max(0.0, min(1.0, self.severidade)))
        self.variacao = float(max(-1.0, self.variacao))

    @property
    def duracao(self) -> int:
        return max(0, self.fim - self.inicio)

    def descricao(self) -> str:
        if self.alvo == ALVO_CARGA:
            quem = self.carga or "demanda total"
            if self.variacao <= -1.0:
                return f"{quem} desligada"
            return f"{quem} {self.variacao * 100:+.0f}%"
        if self.severidade >= 1.0:
            return f"{ROTULOS_ALVO[self.alvo]} indisponível"
        return f"{ROTULOS_ALVO[self.alvo]} −{self.severidade * 100:.0f}% capacidade"

    def to_dict(self) -> dict:
        return asdict(self)


def _hhmm(minuto: int) -> str:
    return f"{minuto // 60:02d}:{minuto % 60:02d}"


def nome_base_mg(mg_ou_nome) -> str:
    """Nome da MG sem o prefixo 'Microrrede: ' usado nos estados do simulador."""
    nome = mg_ou_nome if isinstance(mg_ou_nome, str) else str(mg_ou_nome.nome)
    prefixo = "Microrrede: "
    return nome[len(prefixo):] if nome.startswith(prefixo) else nome


def eventos_da_mg(falhas: Optional[Iterable[EventoFalha]], mg_ou_nome) -> List[EventoFalha]:
    nome = nome_base_mg(mg_ou_nome)
    return [f for f in (falhas or []) if f.microrrede == nome and f.duracao > 0]


def fator_disponibilidade(falhas: Optional[Iterable[EventoFalha]], mg_ou_nome, alvo: str) -> np.ndarray:
    """
    Série (1440) com a fração disponível da fonte em cada minuto (1 = normal,
    0 = indisponível). Eventos sobrepostos ficam com o pior caso.
    """
    disp = np.ones(MINUTOS_DIA)
    for ev in eventos_da_mg(falhas, mg_ou_nome):
        if ev.alvo != alvo:
            continue
        janela = disp[ev.inicio:ev.fim]
        np.minimum(janela, 1.0 - ev.severidade, out=janela)
    return disp


def aplicar_falhas_carga(curva_carga: np.ndarray, mg, falhas: Optional[Iterable[EventoFalha]]) -> np.ndarray:
    """Retorna a curva de carga da MG modificada pelos eventos de falha de carga."""
    curva = np.array(curva_carga, dtype=float).copy()
    eventos = [e for e in eventos_da_mg(falhas, mg) if e.alvo == ALVO_CARGA]
    if not eventos:
        return curva
    cargas_fixas = list(mg.carga.cargaFixa) if getattr(mg, "carga", None) else []
    for ev in eventos:
        sl = slice(ev.inicio, ev.fim)
        if ev.carga:
            for cf in cargas_fixas:
                if cf.nome == ev.carga:
                    perfil = Curva_carga(cf.potencia, cf.tempo_liga, cf.tempo_desliga)
                    curva[sl] += ev.variacao * perfil[sl]
        else:
            curva[sl] *= (1.0 + ev.variacao)
    return np.maximum(curva, 0.0)


def mascara_falhas(falhas: Optional[Iterable[EventoFalha]], mg_ou_nome) -> np.ndarray:
    """Série booleana (1440): True nos minutos com alguma falha ativa na MG."""
    m = np.zeros(MINUTOS_DIA, dtype=bool)
    for ev in eventos_da_mg(falhas, mg_ou_nome):
        m[ev.inicio:ev.fim] = True
    return m


def gerar_falhas_aleatorias(
    microrredes: Iterable,
    alvos: Iterable[str],
    probabilidade: float,
    duracao_min: int,
    duracao_max: int,
    severidade_min: float = 1.0,
    severidade_max: float = 1.0,
    variacao_carga: float = -1.0,
    semente: Optional[int] = None,
) -> List[EventoFalha]:
    """
    Sorteia falhas para cada microrrede.

    Para cada MG (por nome — MGs de estações diferentes com o mesmo nome
    recebem as mesmas falhas) e cada alvo selecionado que a MG possui,
    há ``probabilidade`` de ocorrer uma falha no dia. Início, duração e
    severidade são uniformes nos intervalos dados. Para o alvo 'Carga',
    uma das cargas da MG é escolhida ao acaso e recebe ``variacao_carga``.
    """
    rng = np.random.default_rng(semente)
    alvos = [a for a in ALVOS if a in set(alvos)]
    dmin = int(max(1, min(duracao_min, duracao_max)))
    dmax = int(max(dmin, max(duracao_min, duracao_max)))
    smin, smax = sorted((float(severidade_min), float(severidade_max)))

    por_nome = {}
    for mg in microrredes:
        por_nome.setdefault(nome_base_mg(mg), mg)

    eventos: List[EventoFalha] = []
    for nome in sorted(por_nome):
        mg = por_nome[nome]
        for alvo in alvos:
            # Sorteia sempre, mesmo se a MG não tiver o alvo, para que a
            # sequência aleatória não dependa das fontes de cada MG.
            ocorre = rng.random() < probabilidade
            dur = int(rng.integers(dmin, dmax + 1))
            inicio = int(rng.integers(0, max(1, MINUTOS_DIA - dur + 1)))
            sev = float(rng.uniform(smin, smax)) if smax > smin else smax
            u_carga = rng.random()
            if not ocorre:
                continue
            if alvo == ALVO_CARGA:
                nomes_cargas = sorted({c.nome for c in mg.carga.cargaFixa}) if getattr(mg, "carga", None) else []
                if not nomes_cargas:
                    continue
                carga = nomes_cargas[int(u_carga * len(nomes_cargas))]
                eventos.append(EventoFalha(nome, alvo, inicio, inicio + dur,
                                           variacao=variacao_carga, carga=carga, origem="Aleatória"))
            else:
                if alvo != "Concessionaria" and getattr(mg, alvo.lower(), None) is None:
                    continue
                if alvo == "Concessionaria" and getattr(mg, "concessionaria", None) is None:
                    continue
                eventos.append(EventoFalha(nome, alvo, inicio, inicio + dur,
                                           severidade=sev, origem="Aleatória"))
    return eventos


def tabela_falhas(falhas: Iterable[EventoFalha]) -> List[Dict]:
    """Linhas prontas para exibir os eventos em uma tabela."""
    linhas = []
    for ev in sorted(falhas, key=lambda e: (e.microrrede, e.inicio, e.alvo)):
        linhas.append({
            "Microrrede": ev.microrrede,
            "Alvo": ROTULOS_ALVO[ev.alvo],
            "Carga": ev.carga or ("(total)" if ev.alvo == ALVO_CARGA else "—"),
            "Início": _hhmm(ev.inicio),
            "Fim": _hhmm(ev.fim),
            "Duração (min)": ev.duracao,
            "Efeito": ev.descricao(),
            "Origem": ev.origem,
        })
    return linhas
