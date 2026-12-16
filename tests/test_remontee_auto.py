import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import auth
import remontee_auto

CFG = {
    "demo_mode": False,
    "require_auth": True,
    "api_url": "https://ingest.example/dpe_en_cours/upload",
}
N1, N2, N3 = "2600E0000001A", "2600E0000002B", "2600E0000003C"


def _publie(cle: str, numero: str, publie_le: str = "2026-12-16T09:00:00") -> dict:
    return {"cle": cle, "logiciel": "EXPERTEC", "nom": f"dossier {cle}",
            "numero": numero, "publie_le": publie_le}


class Reponse:
    def __init__(self, code: int, text: str = ""):
        self.status_code, self.text, self.ok = code, text, 200 <= code < 300


class TestRegistre(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "remontee_auto.json"

    def test_registre_cree_a_la_date_du_jour(self):
        registre = remontee_auto.charger(self.path)
        self.assertEqual(registre["depuis"][:10], datetime.now().isoformat()[:10])
        self.assertEqual(registre["transmis"], {})

    def test_registre_illisible_recree(self):
        self.path.write_text("{pas du json", encoding="utf-8")
        self.assertEqual(remontee_auto.charger(self.path)["transmis"], {})


class TestSelection(unittest.TestCase):
    REGISTRE = {"depuis": "2026-12-16T08:00:00",
                "transmis": {"expertec:2": N2, "expertec:3": N1}}

    def _cles(self, *publies) -> list[str]:
        return [p["cle"] for p in remontee_auto.a_remonter(list(publies), self.REGISTRE)]

    def test_publie_avant_l_installation_ignore(self):
        self.assertEqual(self._cles(_publie("expertec:1", N1, "2026-12-15T23:59:59")), [])

    def test_publie_depuis_l_installation_retenu(self):
        self.assertEqual(self._cles(_publie("expertec:1", N1)), ["expertec:1"])

    def test_deja_signale_ignore(self):
        self.assertEqual(self._cles(_publie("expertec:2", N2)), [])

    def test_republie_sous_un_nouveau_numero_retenu(self):
        self.assertEqual(self._cles(_publie("expertec:3", N3)), ["expertec:3"])

    def test_numero_mal_forme_ignore(self):
        self.assertEqual(self._cles(_publie("expertec:1", "en attente")), [])


class TestSignalement(unittest.TestCase):
    def _signaler(self, *reponses):
        with mock.patch.object(auth, "valid_access_token", return_value="jeton"), \
                mock.patch.object(auth, "refresh"), \
                mock.patch.object(remontee_auto.time, "sleep"), \
                mock.patch.object(remontee_auto.requests, "post",
                                  side_effect=list(reponses)) as post:
            return remontee_auto.signaler(CFG, [_publie("expertec:1", N1)]), post

    def test_appel_de_l_endpoint_des_dpe_publies(self):
        ok, post = self._signaler(Reponse(200))
        self.assertTrue(ok)
        self.assertEqual(post.call_args.args[0], "https://ingest.example/dpe_en_cours/publies")
        self.assertEqual(post.call_args.kwargs["json"], {
            "dpes": [{"ref_dossier": "dossier expertec:1", "numero_ademe": N1}]})
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer jeton"})

    def test_jeton_expire_puis_nouvel_essai(self):
        ok, post = self._signaler(Reponse(403, "Access Token Is Expired"), Reponse(200))
        self.assertTrue(ok)
        self.assertEqual(post.call_count, 2)

    def test_refus_definitif_sans_nouvel_essai(self):
        ok, post = self._signaler(Reponse(403, "aucun technicien"))
        self.assertFalse(ok)
        self.assertEqual(post.call_count, 1)

    def test_erreur_serveur_retentee_trois_fois(self):
        ok, post = self._signaler(Reponse(503), Reponse(503), Reponse(503))
        self.assertFalse(ok)
        self.assertEqual(post.call_count, 3)


class TestPassage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "remontee_auto.json"
        remontee_auto.enregistrer({"depuis": "2026-01-01T00:00:00", "transmis": {}}, self.path)

    def _executer(self, publies, cfg=CFG, signale=True, session=True):
        with mock.patch.object(remontee_auto, "publies_expertec", return_value=publies), \
                mock.patch.object(remontee_auto, "publies_liciel", return_value=[]), \
                mock.patch.object(remontee_auto, "session_utilisable",
                                  return_value=session and not cfg.get("demo_mode")), \
                mock.patch.object(remontee_auto, "signaler", return_value=signale) as signaler:
            return remontee_auto.executer(cfg, self.path), signaler

    def test_signale_et_retient(self):
        nombre, signaler = self._executer([_publie("expertec:1", N1), _publie("expertec:2", N2)])
        self.assertEqual(nombre, 2)
        self.assertEqual(len(signaler.call_args.args[1]), 2)
        self.assertEqual(remontee_auto.charger(self.path)["transmis"],
                         {"expertec:1": N1, "expertec:2": N2})

    def test_second_passage_sans_renvoi(self):
        self._executer([_publie("expertec:1", N1)])
        nombre, signaler = self._executer([_publie("expertec:1", N1)])
        self.assertEqual(nombre, 0)
        signaler.assert_not_called()

    def test_echec_non_retenu_donc_retente(self):
        nombre, _ = self._executer([_publie("expertec:1", N1)], signale=False)
        self.assertEqual(nombre, 0)
        self.assertEqual(remontee_auto.charger(self.path)["transmis"], {})

    def test_rien_si_desactive_ou_sans_session(self):
        for cfg, session in (({**CFG, "remontee_auto": False}, True), (CFG, False)):
            _, signaler = self._executer([_publie("expertec:1", N1)], cfg, session=session)
            signaler.assert_not_called()


class TestSession(unittest.TestCase):
    def test_jamais_en_mode_demo_ni_sans_authentification(self):
        self.assertFalse(remontee_auto.session_utilisable({"demo_mode": True}))
        self.assertFalse(remontee_auto.session_utilisable({"demo_mode": False}))

    def test_session_valide_avec_droit_passerelle(self):
        with mock.patch.object(auth, "valid_access_token", return_value="jeton"), \
                mock.patch.object(auth, "has_passerelle_access", return_value=True):
            self.assertTrue(remontee_auto.session_utilisable(CFG))


class TestPubliesLiciel(unittest.TestCase):
    def test_dossier_avec_xml_ademe_date_par_ce_fichier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for nom, numero in (("MTP 0001", N1), ("MTP 0002", None)):
                (root / nom / "XML").mkdir(parents=True)
                (root / nom / "XML" / "Table_Z_DPE_2020_General.xml").write_bytes(b"<r/>")
                if numero:
                    xml = root / nom / f"{numero}.xml"
                    xml.write_bytes(b"<dpe/>")
                    os.utime(xml, (1_800_000_000, 1_800_000_000))
            publies = remontee_auto.publies_liciel({"liciel_root": str(root)})
        self.assertEqual([(p["nom"], p["numero"]) for p in publies], [("MTP 0001", N1)])
        self.assertEqual(
            publies[0]["publie_le"],
            datetime.fromtimestamp(1_800_000_000).isoformat(timespec="seconds"),
        )


if __name__ == "__main__":
    unittest.main()
