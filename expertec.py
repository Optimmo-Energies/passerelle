"""
Lecture des DPE réalisés sous EXPERTEC Pro (Office Expert).

Les DPE ne sont pas des fichiers : EXPERTEC enregistre chaque calcul dans la
table `DPE_history` de sa base Access (voir `expertec_db`). La dernière
sauvegarde d'une mission est le DPE à transmettre, qu'il ait été publié à
l'ADEME ou non.
"""

import re
from pathlib import Path

import expertec_db
from expertec_db import ExpertecError

SOURCE = "Expertec"
_VIDE = "—"


def open_source(cfg: dict) -> Path:
    """Base EXPERTEC du poste. Lève ExpertecError si elle est introuvable."""
    root = expertec_db.find_root(cfg.get("expertec_root", ""))
    if root is None:
        raise ExpertecError("EXPERTEC est introuvable sur ce poste.")
    return expertec_db.database_path(root)


def latest_per_mission(index: list[dict]) -> list[dict]:
    """
    Dernière sauvegarde de chaque mission, de la plus récente à la plus
    ancienne. `index` est trié par identifiant décroissant.
    """
    vues, dernieres = set(), []
    for ligne in index:
        if ligne["id_mission"] not in vues:
            vues.add(ligne["id_mission"])
            dernieres.append(ligne)
    return dernieres


def _fmt(valeur) -> str:
    """Nombre lisible : entier si possible, sinon deux décimales."""
    try:
        n = float(valeur)
    except (TypeError, ValueError):
        return _VIDE
    return str(int(n)) if n.is_integer() else f"{n:.2f}".rstrip("0").rstrip(".")


def _annee(valeur) -> str:
    m = re.search(r"(\d{4})", str(valeur or ""))
    return m.group(1) if m else _VIDE


def _adresse(administratif: dict) -> str:
    bien = ((administratif.get("geolocalisation") or {}).get("adresses") or {}).get(
        "adresse_bien"
    ) or {}
    return (bien.get("label_brut") or bien.get("ban_label") or "").strip() or _VIDE


def calcul_effectue(logement: dict) -> bool:
    """
    Vrai si le DPE porte un résultat de calcul exploitable : une consommation
    et des déperditions d'enveloppe non nulles (une mission sans paroi saisie
    a une consommation mais aucune déperdition).
    """
    sortie = logement.get("sortie") or {}
    conso = (sortie.get("ep_conso") or {}).get("ep_conso_5_usages_m2")
    deperdition = (sortie.get("deperdition") or {}).get("deperdition_enveloppe")
    return bool(conso) and bool(deperdition) and deperdition > 0


def parse_dpe_summary(ligne: dict, numero_ademe: str = "") -> dict:
    """
    Résumé d'une sauvegarde EXPERTEC, au format attendu par l'IHM de
    confirmation, le mail récapitulatif et l'API Opticheck.

    `ligne` est une ligne de `expertec_db.history_rows` (blocs décodés).
    `numero_ademe` n'est retenu que si la sauvegarde a été publiée.
    """
    administratif = ligne.get("administratif") or {}
    logement = ligne.get("logement") or {}
    sortie = logement.get("sortie") or {}
    general = logement.get("caracteristique_generale") or {}
    publie = bool(ligne.get("date_token"))
    return {
        "source": SOURCE,
        "dossier": str(ligne.get("num_mission") or f"mission-{ligne['id_mission']}"),
        "annee": _annee(ligne.get("date_sauvegarde")),
        "annee_construction": (str(general.get("annee_construction") or "") or None),
        "has_dpe": True,
        "donneur_ordre": (administratif.get("nom_proprietaire") or "").strip() or _VIDE,
        "adresse": _adresse(administratif),
        "classe_energie": (sortie.get("ep_conso") or {}).get("classe_bilan_dpe")
        or _VIDE,
        "classe_co2": (sortie.get("emission_ges") or {}).get("classe_emission_ges")
        or _VIDE,
        "consommation": _fmt(ligne.get("consommation")),
        "co2_valeur": _fmt(ligne.get("ges")),
        "surface": _fmt(general.get("surface_habitable_logement")),
        "cout_annuel": _fmt((sortie.get("cout") or {}).get("cout_5_usages")),
        "methode": _VIDE,
        "numero_ademe": (numero_ademe if publie else "") or _VIDE,
        "calcul_effectue": calcul_effectue(logement),
        "expertec": {
            "id_sauvegarde": ligne["id"],
            "id_mission": ligne["id_mission"],
            "date_sauvegarde": ligne.get("date_sauvegarde"),
            "publie_ademe": publie,
        },
    }


def dossiers_avec_resume(base: Path, limit: int | None = 30) -> list[dict]:
    """
    DPE des missions récentes, une ligne par mission, pour la liste de
    sélection de l'IHM. `limit=None` : toutes les missions.
    """
    dernieres = latest_per_mission(expertec_db.history_index(base))
    if limit is not None:
        dernieres = dernieres[:limit]
    lignes = expertec_db.history_rows(base, [l["id"] for l in dernieres])
    numeros = expertec_db.numeros_ademe(base, [l["id_mission"] for l in lignes])
    resumes = []
    for ligne in lignes:
        resume = parse_dpe_summary(ligne, numeros.get(int(ligne["id_mission"]), ""))
        # `path` identifie la ligne dans la fenêtre de sélection ; un DPE
        # EXPERTEC n'a pas de dossier sur disque.
        resume["path"] = f"EXPERTEC:{ligne['id_mission']}"
        resumes.append(resume)
    return resumes


def find_latest(base: Path) -> dict | None:
    """Résumé du DPE le plus récemment calculé, ou None si la base n'en a aucun."""
    resumes = dossiers_avec_resume(base, limit=1)
    return resumes[0] if resumes else None


def read_dpe(base: Path, id_mission: int) -> dict:
    """
    Dernière sauvegarde de la mission, relue à l'instant de l'envoi :
    {"summary", "administratif", "logement"}. Lève ExpertecError si la
    mission n'a plus de DPE.
    """
    ligne = expertec_db.latest_history_row(base, id_mission)
    if ligne is None:
        raise ExpertecError(f"Aucun DPE enregistré pour la mission {id_mission}.")
    numero = expertec_db.numeros_ademe(base, [id_mission]).get(int(id_mission), "")
    return {
        "summary": parse_dpe_summary(ligne, numero),
        "administratif": ligne["administratif"],
        "logement": ligne["logement"],
    }
