"""
Détection « le calcul a été lancé » (retour EX'IM, 04-07/12/2026).

Analys'immo ne remplit pas toujours `XDPEsortieMoteur.Ctotal` : sur certains
dossiers calculés, seuls `CtotalaPV`, `CtotalEf` et `XDPEdetailCalcul` portent
les résultats. L'envoi était alors refusé à tort avec « Le calcul n'a pas été
lancé ».
"""
import adn


def test_calcul_detecte_sans_ctotal():
    sortie = {"Ctotal": None, "CtotalEf": 162520.2, "CtotalaPV": 227348.2}
    calcul = {"consommationAnnuelleEP": 227348.2,
              "consommationAnnuelleEPParm2": 409.9}
    assert adn.calcul_effectue(sortie, calcul)
    assert adn.conso_ep_totale(sortie, calcul) == 227348.2


def test_calcul_detecte_par_detail_calcul_seul():
    assert adn.calcul_effectue({"Ctotal": None},
                               {"consommationAnnuelleEP": 14853.8})
    assert adn.conso_ep_totale({}, {"consommationAnnuelleEP": 14853.8}) == 14853.8


def test_ctotal_reste_prioritaire():
    assert adn.conso_ep_totale({"Ctotal": 100.0, "CtotalaPV": 90.0},
                               {"consommationAnnuelleEP": 80.0}) == 100.0


def test_calcul_non_lance():
    # Moteur jamais lancé : lignes absentes, vides ou à zéro.
    assert not adn.calcul_effectue(None, None)
    assert not adn.calcul_effectue({"Ctotal": None}, {})
    assert not adn.calcul_effectue({"Ctotal": 0, "CtotalEf": 0.0},
                                   {"consommationAnnuelleEPParm2": 0})
    assert adn.conso_ep_totale({"Ctotal": 0}, {}) is None
