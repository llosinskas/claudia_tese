"""Testes das falhas nas fontes e nas cargas do simulador do mercado."""
import sys
import os

import numpy as np
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from analises.config import ConfigAnalise
from mercado.falhas import (
    EventoFalha,
    fator_disponibilidade,
    gerar_falhas_aleatorias,
)
from mercado.simulacao_simultanea import SimuladorMercado
from models.Microrrede import Microrrede
from models.CRUD import Ler


def test_fator_disponibilidade_pior_caso():
    falhas = [
        EventoFalha("MG", "Diesel", 60, 120, severidade=0.5),
        EventoFalha("MG", "Diesel", 90, 150, severidade=1.0),
        EventoFalha("Outra", "Diesel", 0, 1440),
    ]
    d = fator_disponibilidade(falhas, "MG", "Diesel")
    assert d[59] == 1.0
    assert d[60] == pytest.approx(0.5)
    assert d[100] == 0.0
    assert d[149] == 0.0
    assert d[150] == 1.0
    assert np.all(fator_disponibilidade(falhas, "MG", "Solar") == 1.0)


@pytest.fixture(scope="module")
def mgs_verao():
    mgs = [m for m in Ler(Microrrede) if m.estacao == "Verão"]
    if len(mgs) < 2:
        pytest.skip("Banco sem microrredes de exemplo")
    return mgs


def test_falhas_aleatorias_reprodutiveis(mgs_verao):
    kw = dict(alvos=["Solar", "Diesel", "Concessionaria", "Carga"], probabilidade=0.6,
              duracao_min=10, duracao_max=60, semente=7)
    a = gerar_falhas_aleatorias(mgs_verao, **kw)
    b = gerar_falhas_aleatorias(mgs_verao, **kw)
    assert a and [e.to_dict() for e in a] == [e.to_dict() for e in b]
    for e in a:
        assert 10 <= e.duracao <= 60


def test_sem_falhas_nao_gera_energia_nao_suprida(mgs_verao):
    r = SimuladorMercado(mgs_verao, ConfigAnalise()).simular()
    assert r.energia_nao_suprida_total_kwh == 0.0


def test_apagao_e_mercado_p2p(mgs_verao):
    nome = mgs_verao[0].nome
    falhas = [EventoFalha(nome, "Concessionaria", 18 * 60, 21 * 60)]
    r = SimuladorMercado(mgs_verao, ConfigAnalise(falhas=falhas)).simular()
    est = r.estados[f"Microrrede: {nome}"]
    janela = slice(18 * 60, 21 * 60)
    # Nenhuma energia da rede durante o apagão
    assert est.uso_concessionaria[janela].sum() == 0.0
    # Balanço: a demanda é suprida por fontes locais, P2P ou fica não suprida
    suprido = (est.uso_solar + est.uso_bateria + est.uso_diesel + est.uso_biogas
               + est.uso_concessionaria + est.energia_comprada + est.energia_nao_suprida
               - est.energia_vendida)
    assert np.allclose(suprido[janela], est.curva_carga[janela], atol=1e-6)


def test_custo_deficit_penaliza(mgs_verao):
    nome = mgs_verao[0].nome
    falhas = [EventoFalha(nome, "Concessionaria", 0, 1440)]
    sem = SimuladorMercado(mgs_verao, ConfigAnalise(falhas=falhas)).simular()
    com = SimuladorMercado(mgs_verao, ConfigAnalise(falhas=falhas, custo_deficit=10.0)).simular()
    ens = sem.energia_nao_suprida_total_kwh
    if ens <= 0:
        pytest.skip("Cenário sem energia não suprida")
    custo_sem = sum(sem.custo_total_por_mg.values())
    custo_com = sum(com.custo_total_por_mg.values())
    assert custo_com == pytest.approx(custo_sem + 10.0 * ens, rel=1e-9)


def test_falha_de_carga_desliga(mgs_verao):
    mg = mgs_verao[0]
    falhas = [EventoFalha(mg.nome, "Carga", 0, 1440, variacao=-1.0)]
    r = SimuladorMercado(mgs_verao, ConfigAnalise(falhas=falhas)).simular()
    est = r.estados[f"Microrrede: {mg.nome}"]
    assert est.curva_carga.sum() == 0.0
    assert est.curva_carga_nominal.sum() > 0.0
