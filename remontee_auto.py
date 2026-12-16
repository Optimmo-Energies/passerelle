"""
Remontée automatique des DPE publiés à l'ADEME (EXPERTEC Pro et LICIEL).

Au démarrage de la Passerelle puis toutes les 12 heures, les DPE publiés depuis
l'installation sont signalés à Opticheck (dossier et n° ADEME) sans action du
diagnostiqueur : Opticheck récupère ensuite le DPE officiel et l'analyse. Un
registre local retient, par dossier, le n° ADEME déjà signalé : un DPE republié
sous un nouveau numéro repart, un DPE déjà signalé ne repart pas.

Les envois manuels ne sont pas concernés, Analys'immo non plus.
"""

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

import auth
import config
import recap

REGISTRE = config.CONFIG_FILE.parent / "remontee_auto.json"
NUMERO_ADEME = re.compile(r"^[A-Z0-9]{13}$")
# Nombre de DPE par appel, limite fixée par l'API.
TAILLE_ENVOI = 500
_DELAI_DEMARRAGE_SECONDES = 60


def _maintenant() -> str:
    return datetime.now().isoformat(timespec="seconds")


def charger(path: Path = REGISTRE) -> dict:
    """
    Registre des remontées : {"depuis", "transmis"}. Absent ou illisible, il
    est recréé avec `depuis` à l'instant présent : seuls les DPE publiés
    ensuite seront remontés.
    """
    try:
        registre = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(registre, dict) or "depuis" not in registre:
            raise ValueError("registre incomplet")
    except (OSError, ValueError):
        registre = {"depuis": _maintenant()}
    registre.setdefault("transmis", {})
    return registre


def enregistrer(registre: dict, path: Path = REGISTRE) -> None:
    """Écrit le registre sur disque (écriture atomique)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registre, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def a_remonter(publies: list[dict], registre: dict) -> list[dict]:
    """
    DPE publiés à signaler : n° ADEME bien formé, publiés depuis
    l'installation, et dont le numéro n'a pas déjà été signalé.
    """
    return [
        p
        for p in publies
        if NUMERO_ADEME.match(p["numero"])
        and p["publie_le"] >= registre["depuis"]
        and registre["transmis"].get(p["cle"]) != p["numero"]
    ]


def cle_expertec(id_mission) -> str:
    return f"expertec:{int(id_mission)}"


def cle_liciel(dossier: Path) -> str:
    return f"liciel:{Path(dossier).resolve()}"


def publies_expertec(cfg: dict) -> list[dict]:
    """DPE EXPERTEC dont le dernier calcul est publié à l'ADEME."""
    import diag_setup
    import expertec
    import expertec_db

    if not diag_setup.expertec_present(cfg):
        return []
    base = expertec.open_source(cfg)
    dernieres = [
        l
        for l in expertec.latest_per_mission(expertec_db.history_index(base))
        if l.get("date_token")
    ]
    numeros = expertec_db.numeros_ademe(base, [l["id_mission"] for l in dernieres])

    return [
        {
            "cle": cle_expertec(l["id_mission"]),
            "logiciel": "EXPERTEC",
            "nom": str(l.get("num_mission") or l["id_mission"]),
            "numero": str(numeros[int(l["id_mission"])]).strip(),
            "publie_le": str(l["date_token"]),
        }
        for l in dernieres
        if int(l["id_mission"]) in numeros
    ]


def publies_liciel(cfg: dict) -> list[dict]:
    """Dossiers LICIEL portant un XML ADEME (DPE publié), datés par ce fichier."""
    import diag_setup
    import liciel

    root = cfg.get("liciel_root", "")
    if not diag_setup.liciel_present(root):
        return []

    publies = []
    for dossier in liciel.list_dossiers(root, only_with_dpe=True):
        numero = liciel.find_ademe_number(dossier)
        if not numero:
            continue
        date = datetime.fromtimestamp((dossier / f"{numero}.xml").stat().st_mtime)
        publies.append(
            {
                "cle": cle_liciel(dossier),
                "logiciel": "LICIEL",
                "nom": dossier.name,
                "numero": numero,
                "publie_le": date.isoformat(timespec="seconds"),
            }
        )
    return publies


def session_utilisable(cfg: dict) -> bool:
    """Vrai si un envoi réel peut partir sans rien demander à l'utilisateur."""
    if cfg.get("demo_mode", True) or not cfg.get("require_auth"):
        return False
    return bool(auth.valid_access_token(cfg)) and auth.has_passerelle_access()


def url_publies(cfg: dict) -> str:
    """Adresse d'inscription des DPE publiés, déduite de celle de l'envoi."""
    return cfg["api_url"].rstrip("/").rsplit("/", 1)[0] + "/publies"


def signaler(cfg: dict, publies: list[dict]) -> bool:
    """
    Signale à Opticheck des DPE publiés (dossier et n° ADEME). Renvoie vrai
    s'ils sont enregistrés ; faux sinon (ils seront signalés au passage suivant).
    """
    body = {
        "dpes": [
            {"ref_dossier": p["nom"], "numero_ademe": p["numero"]} for p in publies
        ]
    }
    for tentative in range(3):
        token = auth.valid_access_token(cfg)
        if not token:
            return False
        try:
            resp = requests.post(
                url_publies(cfg),
                json=body,
                timeout=60,
                headers={"Authorization": f"Bearer {token}"},
            )
        except requests.RequestException as e:
            recap._log(f"remontée auto : réseau ({e}), tentative {tentative + 1}/3")
            time.sleep(5 * (tentative + 1))
            continue
        if resp.status_code == 403 and "Access Token Is Expired" in resp.text:
            auth.refresh(cfg)
            continue
        if resp.ok:
            recap._log(f"remontée auto : {len(publies)} DPE publié(s) signalé(s)")
            return True
        recap._log(f"remontée auto : HTTP {resp.status_code} {resp.text[:300]}")
        if resp.status_code < 500:
            return False
        time.sleep(5 * (tentative + 1))
    return False


def executer(cfg: dict, path: Path = REGISTRE) -> int:
    """
    Un passage de remontée : signale les DPE publiés en attente et renvoie leur
    nombre. Ne fait rien en mode démo ou sans session Espace Pro valide.
    """
    registre = charger(path)
    enregistrer(registre, path)  # fige `depuis` dès le premier passage
    if not cfg.get("remontee_auto", True) or not session_utilisable(cfg):
        return 0
    publies = []
    for source in (publies_expertec, publies_liciel):
        try:
            publies += source(cfg)
        except Exception as e:
            recap._log(
                f"remontée auto : lecture impossible ({source.__name__}) : {e!r}"
            )
    en_attente = a_remonter(publies, registre)
    signales = 0
    for debut in range(0, len(en_attente), TAILLE_ENVOI):
        paquet = en_attente[debut : debut + TAILLE_ENVOI]
        if not signaler(cfg, paquet):
            break
        registre["transmis"].update({p["cle"]: p["numero"] for p in paquet})
        enregistrer(registre, path)
        signales += len(paquet)
    return signales


class Planificateur:
    """Lance `executer` peu après le démarrage, puis à intervalle régulier."""

    def __init__(self, cfg: dict):
        self._cfg = cfg
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Planificateur":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        attente = _DELAI_DEMARRAGE_SECONDES
        while not self._stop.wait(attente):
            try:
                executer(self._cfg)
            except Exception as e:
                recap._log(f"remontée auto : erreur inattendue {e!r}")
            attente = max(1, float(self._cfg.get("remontee_auto_heures", 12))) * 3600
