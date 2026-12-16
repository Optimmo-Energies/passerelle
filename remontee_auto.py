"""
Remontée automatique des DPE publiés à l'ADEME (EXPERTEC Pro et LICIEL).

Au démarrage de la Passerelle puis toutes les 12 heures, les DPE publiés depuis
l'installation et pas encore transmis sont envoyés à Opticheck sans action du
diagnostiqueur. Un registre local retient, par dossier, le n° ADEME déjà
transmis : un DPE republié sous un nouveau numéro repart, un DPE déjà envoyé
(à la main ou automatiquement) ne repart pas.

Analys'immo n'est pas concerné.
"""

import json
import threading
from datetime import datetime
from pathlib import Path

import auth
import config
import recap

REGISTRE = config.CONFIG_FILE.parent / "remontee_auto.json"
# Un DPE dont l'envoi échoue est retenté aux passages suivants, dans cette limite.
MAX_ECHECS = 3
_DELAI_DEMARRAGE_SECONDES = 60


def _maintenant() -> str:
    return datetime.now().isoformat(timespec="seconds")


def charger(path: Path = REGISTRE) -> dict:
    """
    Registre des remontées : {"depuis", "transmis", "echecs"}. Absent ou
    illisible, il est recréé avec `depuis` à l'instant présent : seuls les DPE
    publiés ensuite seront remontés.
    """
    try:
        registre = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(registre, dict) or "depuis" not in registre:
            raise ValueError("registre incomplet")
    except (OSError, ValueError):
        registre = {"depuis": _maintenant()}
    registre.setdefault("transmis", {})
    registre.setdefault("echecs", {})
    return registre


def enregistrer(registre: dict, path: Path = REGISTRE) -> None:
    """Écrit le registre sur disque (écriture atomique)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registre, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def noter(cle: str, numero: str | None, path: Path = REGISTRE) -> None:
    """Retient qu'un DPE publié (n° ADEME `numero`) a été transmis. Sans numéro : sans effet."""
    numero = (numero or "").strip()
    if not numero or numero == "—":
        return
    registre = charger(path)
    registre["transmis"][cle] = numero
    registre["echecs"].pop(cle, None)
    enregistrer(registre, path)


def a_remonter(publies: list[dict], registre: dict) -> list[dict]:
    """
    DPE publiés à transmettre : publiés depuis l'installation, dont le n° ADEME
    n'a pas déjà été transmis, et qui n'ont pas épuisé leurs tentatives.
    """
    return [
        p
        for p in publies
        if p["publie_le"] >= registre["depuis"]
        and registre["transmis"].get(p["cle"]) != p["numero"]
        and registre["echecs"].get(p["cle"], 0) < MAX_ECHECS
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

    def envoyer(id_mission):
        import send

        dpe = expertec.read_dpe(base, id_mission)
        return dpe["summary"], send.send_expertec_dpe(dpe, cfg)

    return [
        {
            "cle": cle_expertec(l["id_mission"]),
            "logiciel": "EXPERTEC",
            "nom": str(l.get("num_mission") or l["id_mission"]),
            "numero": numeros[int(l["id_mission"])],
            "publie_le": str(l["date_token"]),
            "envoyer": lambda m=l["id_mission"]: envoyer(m),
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

    def envoyer(dossier: Path):
        import send

        summary = liciel.parse_dpe_summary(dossier)
        xml_files = liciel.get_xml_files(dossier)
        return summary, send.send_dpe(xml_files, summary, cfg, dossier=dossier)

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
                "envoyer": lambda d=dossier: envoyer(d),
            }
        )
    return publies


def session_utilisable(cfg: dict) -> bool:
    """Vrai si un envoi réel peut partir sans rien demander à l'utilisateur."""
    if cfg.get("demo_mode", True):
        return False
    if not cfg.get("require_auth"):
        return True
    return bool(auth.valid_access_token(cfg)) and auth.has_passerelle_access()


def avec_ecarts(lot: recap.Lot) -> bool:
    """Vrai si au moins une analyse du lot relève un écart."""
    return any(a.get("ecarts") for item in lot.items for a in item.get("analyses", []))


def _transmettre(publie: dict, registre: dict, lot: recap.Lot) -> None:
    """Envoie un DPE publié et met le registre à jour (succès ou échec compté)."""
    cle = publie["cle"]
    try:
        summary, result = publie["envoyer"]()
    except auth.ReauthRequired:
        raise
    except Exception as e:
        registre["echecs"][cle] = registre["echecs"].get(cle, 0) + 1
        recap._log(
            f"remontée auto : échec {publie['logiciel']} {publie['nom']} : {e!r}"
        )
        return
    registre["transmis"][cle] = publie["numero"]
    registre["echecs"].pop(cle, None)
    lot.transmis(summary, publie["logiciel"], result)


def executer(cfg: dict, icon=None, path: Path = REGISTRE) -> int:
    """
    Un passage de remontée : transmet les DPE publiés en attente et renvoie
    leur nombre. Le mail récapitulatif ne part que si une analyse relève un
    écart. Ne fait rien en mode démo ou sans session Espace Pro valide.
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
    lot = recap.Lot()
    for publie in a_remonter(publies, registre):
        try:
            _transmettre(publie, registre, lot)
        except auth.ReauthRequired:
            break  # session expirée : on reprendra au prochain passage
        enregistrer(registre, path)
    if avec_ecarts(lot):
        recap.dispatch(lot, cfg, icon)
    return len(lot.items)


class Planificateur:
    """Lance `executer` peu après le démarrage, puis à intervalle régulier."""

    def __init__(self, cfg: dict, icon=None):
        self._cfg, self._icon = cfg, icon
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
                executer(self._cfg, self._icon)
            except Exception as e:
                recap._log(f"remontée auto : erreur inattendue {e!r}")
            attente = max(1, float(self._cfg.get("remontee_auto_heures", 12))) * 3600
