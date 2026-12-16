import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import auth
import recap
import remontee_auto
import send

ANALYSE_AVEC_ECART = {"lettre_dpe": "E", "ecarts": [{"type": "SANS_PORTE"}]}
ANALYSE_SANS_ECART = {"lettre_dpe": "C", "ecarts": []}
CFG = {"demo_mode": False, "require_auth": False}


def _resultat(analyse: dict) -> send.Transmission:
    return send.Transmission("ok", {"results": [{"analysis": analyse}]})


def _publie(cle: str, numero: str, publie_le: str, analyse=ANALYSE_SANS_ECART, erreur=None):
    """DPE publié factice ; `envois` compte les appels d'envoi."""
    envois = []

    def envoyer():
        envois.append(cle)
        if erreur:
            raise erreur
        return {"dossier": cle, "adresse": "1 rue de l'Exemple"}, _resultat(analyse)

    return {"cle": cle, "logiciel": "EXPERTEC", "nom": cle, "numero": numero,
            "publie_le": publie_le, "envoyer": envoyer, "envois": envois}


class TestRegistre(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "remontee_auto.json"

    def test_registre_cree_a_la_date_du_jour(self):
        registre = remontee_auto.charger(self.path)
        self.assertEqual(registre["depuis"][:10], datetime.now().isoformat()[:10])
        self.assertEqual((registre["transmis"], registre["echecs"]), ({}, {}))

    def test_registre_illisible_recree(self):
        self.path.write_text("{pas du json", encoding="utf-8")
        self.assertEqual(remontee_auto.charger(self.path)["transmis"], {})

    def test_noter_un_envoi_manuel(self):
        remontee_auto.noter("expertec:7", "2600E0000001A", self.path)
        self.assertEqual(
            remontee_auto.charger(self.path)["transmis"], {"expertec:7": "2600E0000001A"}
        )

    def test_noter_sans_numero_sans_effet(self):
        remontee_auto.noter("expertec:7", "—", self.path)
        remontee_auto.noter("expertec:8", None, self.path)
        self.assertFalse(self.path.exists())


class TestSelection(unittest.TestCase):
    REGISTRE = {"depuis": "2026-12-16T08:00:00",
                "transmis": {"expertec:2": "NUM-2", "expertec:3": "ANCIEN"},
                "echecs": {"expertec:4": remontee_auto.MAX_ECHECS}}

    def _cles(self, *publies) -> list[str]:
        return [p["cle"] for p in remontee_auto.a_remonter(list(publies), self.REGISTRE)]

    def test_publie_avant_l_installation_ignore(self):
        self.assertEqual(self._cles(_publie("expertec:1", "N", "2026-12-15T23:59:59")), [])

    def test_publie_depuis_l_installation_retenu(self):
        self.assertEqual(
            self._cles(_publie("expertec:1", "N", "2026-12-16T09:00:00")), ["expertec:1"]
        )

    def test_deja_transmis_ignore(self):
        self.assertEqual(self._cles(_publie("expertec:2", "NUM-2", "2026-12-17T09:00:00")), [])

    def test_republie_sous_un_nouveau_numero_retenu(self):
        self.assertEqual(
            self._cles(_publie("expertec:3", "NOUVEAU", "2026-12-17T09:00:00")),
            ["expertec:3"],
        )

    def test_echecs_repetes_abandonnes(self):
        self.assertEqual(self._cles(_publie("expertec:4", "N", "2026-12-17T09:00:00")), [])


class TestPassage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "remontee_auto.json"
        remontee_auto.enregistrer(
            {"depuis": "2026-01-01T00:00:00", "transmis": {}, "echecs": {}}, self.path
        )

    def _executer(self, publies: list[dict], cfg: dict = CFG) -> tuple[int, mock.Mock]:
        with mock.patch.object(
            remontee_auto, "publies_expertec", return_value=publies
        ), mock.patch.object(
            remontee_auto, "publies_liciel", return_value=[]
        ), mock.patch.object(recap, "dispatch") as dispatch:
            return remontee_auto.executer(cfg, path=self.path), dispatch

    def test_envoi_et_mail_en_cas_d_ecart(self):
        publie = _publie("expertec:1", "N1", "2026-12-16T09:00:00", ANALYSE_AVEC_ECART)
        nombre, dispatch = self._executer([publie])
        self.assertEqual(nombre, 1)
        dispatch.assert_called_once()
        self.assertEqual(remontee_auto.charger(self.path)["transmis"], {"expertec:1": "N1"})

    def test_pas_de_mail_sans_ecart(self):
        nombre, dispatch = self._executer([_publie("expertec:1", "N1", "2026-12-16T09:00:00")])
        self.assertEqual(nombre, 1)
        dispatch.assert_not_called()

    def test_second_passage_sans_renvoi(self):
        publie = _publie("expertec:1", "N1", "2026-12-16T09:00:00")
        self._executer([publie])
        self._executer([publie])
        self.assertEqual(len(publie["envois"]), 1)

    def test_echec_compte_et_retente(self):
        publie = _publie("expertec:1", "N1", "2026-12-16T09:00:00", erreur=ValueError("x"))
        for _ in range(remontee_auto.MAX_ECHECS + 2):
            self._executer([publie])
        self.assertEqual(len(publie["envois"]), remontee_auto.MAX_ECHECS)
        self.assertEqual(remontee_auto.charger(self.path)["transmis"], {})

    def test_session_expiree_arrete_le_passage(self):
        premier = _publie("expertec:1", "N1", "2026-12-16T09:00:00",
                          erreur=auth.ReauthRequired("expirée"))
        second = _publie("expertec:2", "N2", "2026-12-16T09:00:00")
        self._executer([premier, second])
        self.assertEqual(second["envois"], [])
        self.assertEqual(remontee_auto.charger(self.path)["echecs"], {})

    def test_rien_en_mode_demo_ni_desactive(self):
        publie = _publie("expertec:1", "N1", "2026-12-16T09:00:00")
        self._executer([publie], {"demo_mode": True})
        self._executer([publie], {**CFG, "remontee_auto": False})
        self.assertEqual(publie["envois"], [])

    def test_rien_sans_session_valide(self):
        publie = _publie("expertec:1", "N1", "2026-12-16T09:00:00")
        with mock.patch.object(auth, "valid_access_token", return_value=None):
            self._executer([publie], {"demo_mode": False, "require_auth": True})
        self.assertEqual(publie["envois"], [])


class TestPubliesLiciel(unittest.TestCase):
    def test_dossier_avec_xml_ademe_date_par_ce_fichier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for nom, numero in (("MTP 0001", "2600E0000001A"), ("MTP 0002", None)):
                (root / nom / "XML").mkdir(parents=True)
                (root / nom / "XML" / "Table_Z_DPE_2020_General.xml").write_bytes(b"<r/>")
                if numero:
                    xml = root / nom / f"{numero}.xml"
                    xml.write_bytes(b"<dpe/>")
                    os.utime(xml, (1_800_000_000, 1_800_000_000))
            publies = remontee_auto.publies_liciel({"liciel_root": str(root)})
        self.assertEqual([p["numero"] for p in publies], ["2600E0000001A"])
        self.assertEqual(
            publies[0]["publie_le"],
            datetime.fromtimestamp(1_800_000_000).isoformat(timespec="seconds"),
        )
        self.assertTrue(publies[0]["cle"].startswith("liciel:"))


if __name__ == "__main__":
    unittest.main()
