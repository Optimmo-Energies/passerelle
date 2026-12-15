import io
import json
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

import expertec
import send

FIXTURES = Path(__file__).parent / "fixtures" / "expertec"


def _dpe(**surcharge) -> dict:
    """DPE tel que renvoyé par expertec.read_dpe, à partir de la sauvegarde anonymisée."""
    blocs = json.loads((FIXTURES / "sauvegarde.json").read_text(encoding="utf-8"))
    ligne = {
        "id": 349, "id_mission": 6923, "num_mission": "TEST/0001",
        "date_sauvegarde": "2026-11-05T14:51:31", "consommation": 216.15,
        "ges": 8.27, "date_token": None, **blocs,
    }
    summary = {**expertec.parse_dpe_summary(ligne), **surcharge}
    return {"summary": summary, **blocs}


class TestEnvoiExpertec(unittest.TestCase):
    def _envoyer(self, dpe: dict) -> tuple[zipfile.ZipFile, str, dict]:
        with mock.patch.object(send, "_deliver", return_value="ok") as deliver:
            self.assertEqual(send.send_expertec_dpe(dpe, {"demo_mode": True}), "ok")
        zip_data, filename, summary, _ = deliver.call_args.args
        return zipfile.ZipFile(io.BytesIO(zip_data)), filename, summary

    def test_archive_avec_xml_ademe(self):
        archive, filename, summary = self._envoyer(_dpe())
        noms = archive.namelist()
        self.assertIn("DPE_ADEME/expertec_TEST-0001_349.xml", noms)
        self.assertIn("liciel_summary.json", noms)
        self.assertIn("EXPERTEC/logement.json", noms)
        racine = ET.fromstring(archive.read("DPE_ADEME/expertec_TEST-0001_349.xml"))
        self.assertEqual(racine.tag, "dpe")
        self.assertRegex(filename, r"^DPE_EXPERTEC_TEST-0001_\d{8}_\d{6}\.zip$")
        self.assertEqual(summary["xml_ademe_source"], "reconstruit_expertec")
        self.assertTrue(summary["xml_ademe_joint"])

    def test_resume_identique_dans_l_archive(self):
        archive, _, summary = self._envoyer(_dpe())
        self.assertEqual(json.loads(archive.read("summary.json")), summary)

    def test_dpe_sans_calcul_refuse(self):
        with mock.patch.object(send, "_deliver") as deliver:
            with self.assertRaisesRegex(ValueError, "calcul"):
                send.send_expertec_dpe(_dpe(calcul_effectue=False), {})
        deliver.assert_not_called()


if __name__ == "__main__":
    unittest.main()
