"""
Actions du menu pour EXPERTEC Pro : envoi du dernier DPE calculé et choix des
DPE à envoyer. Les outils communs de la zone de notification (authentification,
reconnexion, suivi des échecs) sont fournis par `tray` au moyen de `Outils`.
"""

from dataclasses import dataclass
from typing import Callable

import auth
import dialog
import expertec
import recap
import remontee_auto
import send

LOGICIEL = "EXPERTEC"
STATUS_LABEL = "EXPERTEC Pro : prêt à transmettre"
_SESSION_EXPIREE = (
    "Session Espace Pro expirée pendant l'envoi.\n"
    "Une reconnexion va vous être proposée."
)


@dataclass(frozen=True)
class Outils:
    """Fonctions de `tray` dont les actions EXPERTEC ont besoin."""

    set_alert: Callable
    ensure_authenticated: Callable
    propose_reconnect: Callable
    envoi: Callable


def send_one(base, resume: dict, cfg: dict, lot: recap.Lot, envoi: Callable) -> str:
    """
    Transmet le DPE de la mission décrite par `resume`. Le DPE est relu dans
    la base à l'instant de l'envoi : c'est le dernier calcul enregistré qui part.
    """

    def _transmettre() -> str:
        dpe = expertec.read_dpe(base, resume["expertec"]["id_mission"])
        result = send.send_expertec_dpe(dpe, cfg)
        if not cfg.get("demo_mode", True):
            remontee_auto.noter(
                remontee_auto.cle_expertec(resume["expertec"]["id_mission"]),
                dpe["summary"]["numero_ademe"],
            )
        lot.transmis(dpe["summary"], LOGICIEL, result)
        return result

    return envoi(lot, resume.get("dossier"), LOGICIEL, _transmettre)


def send_selection(
    base, selection: list[dict], cfg: dict, lot: recap.Lot, envoi: Callable
) -> tuple[str, bool]:
    """
    Transmet les DPE sélectionnés. Renvoie le compte rendu à afficher et un
    booléen vrai si la session Espace Pro a expiré en cours de lot.
    """
    ok, errors, reauth = [], [], False
    for item in selection:
        try:
            send_one(base, item, cfg, lot, envoi)
            ok.append(item["dossier"])
        except auth.ReauthRequired:
            reauth = True
            break
        except Exception as e:
            errors.append(f"{item['dossier']} : {e}")
    lines = [f"{len(ok)} DPE transmis avec succès."]
    if ok:
        lines.append("• " + "\n• ".join(ok))
    if errors:
        lines.append(f"\nErreur(s) ({len(errors)}) :")
        lines.append("• " + "\n• ".join(errors))
    if reauth:
        lines.append(
            "\n⚠ Session Espace Pro expirée : une reconnexion va vous être "
            "proposée. Relancez ensuite l'envoi des DPE restants."
        )
    return "\n".join(lines), reauth


def _open(icon, cfg: dict, outils: Outils, limit: int | None):
    """Base et DPE récents, ou None après avoir expliqué pourquoi à l'utilisateur."""
    outils.set_alert(icon, False)
    if not outils.ensure_authenticated(icon, cfg):
        return None
    try:
        base = expertec.open_source(cfg)
        resumes = expertec.dossiers_avec_resume(base, limit=limit)
    except Exception as e:
        dialog.show_message(f"Lecture d'EXPERTEC impossible :\n\n{e}")
        return None
    if not resumes:
        dialog.show_message(
            "Aucun DPE calculé dans EXPERTEC.\n\n"
            "Lancez le calcul du DPE dans EXPERTEC, puis relancez l'envoi."
        )
        return None
    return base, resumes


def on_send(icon, cfg: dict, outils: Outils) -> None:
    """Envoi rapide du dernier DPE calculé dans EXPERTEC."""
    ouvert = _open(icon, cfg, outils, limit=1)
    if ouvert is None:
        return
    base, (resume, *_) = ouvert
    state = {"reauth": False}

    def do_send() -> str:
        lot = recap.Lot()
        try:
            return send_one(base, resume, cfg, lot, outils.envoi)
        except auth.ReauthRequired:
            state["reauth"] = True
            return _SESSION_EXPIREE
        except Exception as e:
            return f"Erreur lors de l'envoi :\n{e}"
        finally:
            recap.dispatch(lot, cfg, icon)

    dialog.show_confirmation_dialog(resume, 1, do_send)
    if state["reauth"] and outils.propose_reconnect(
        icon,
        cfg,
        "Votre session Espace Pro a expiré.\nReconnectez-vous pour transmettre ce DPE.",
    ):
        dialog.show_message(do_send())


def on_select(icon, cfg: dict, outils: Outils) -> None:
    """Ouvre la liste des DPE EXPERTEC récents pour en choisir un ou plusieurs."""
    ouvert = _open(icon, cfg, outils, limit=cfg.get("dossier_list_limit", 30))
    if ouvert is None:
        return
    base, resumes = ouvert
    state = {"reauth": False}

    def on_send_selection(selection: list[dict]) -> str:
        lot = recap.Lot()
        try:
            message, state["reauth"] = send_selection(
                base, selection, cfg, lot, outils.envoi
            )
            return message
        finally:
            recap.dispatch(lot, cfg, icon)

    dialog.show_dossier_selection_dialog(
        resumes,
        on_send_selection,
        load_all=lambda: expertec.dossiers_avec_resume(base, limit=None),
    )
    if state["reauth"]:
        outils.propose_reconnect(
            icon,
            cfg,
            "Votre session Espace Pro a expiré.\n"
            "Reconnectez-vous, puis relancez l'envoi des DPE restants.",
        )
