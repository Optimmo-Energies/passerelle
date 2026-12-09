import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import liciel


def _creer_dossier(parent: Path, nom: str, mtime: int, dpe: bool = True) -> Path:
    """Dossier LICIEL minimal : un sous-dossier XML, daté `mtime`."""
    dossier = parent / nom
    (dossier / "XML").mkdir(parents=True)
    if dpe:
        (dossier / "XML" / "Table_Z_DPE_2020_General.xml").write_bytes(
            b"<r><LiColonne_txtLettreEnergie>D</LiColonne_txtLettreEnergie></r>"
        )
    for chemin in (*(dossier / "XML").iterdir(), dossier):
        os.utime(chemin, (mtime, mtime))
    return dossier


class TestListeLiciel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_sous_dossier_de_rangement_au_nom_libre(self):
        _creer_dossier(self.root / "Dossiers_2025", "MTP 0900", 1000)
        _creer_dossier(self.root / "2026", "MTP 1600", 3000)
        _creer_dossier(self.root, "MTP 0001", 2000)
        noms = [d.name for d in liciel.list_dossiers(str(self.root))]
        self.assertEqual(noms, ["MTP 1600", "MTP 0001", "MTP 0900"])

    def test_liste_initiale_limitee_aux_plus_recents(self):
        for i in range(35):
            _creer_dossier(self.root / "2026", f"MTP {i:04d}", 1000 + i)
        resumes = liciel.dossiers_avec_resume(str(self.root), limit=30)
        self.assertEqual(len(resumes), 30)
        self.assertEqual(resumes[0]["dossier"], "MTP 0034")
        self.assertEqual(resumes[0]["classe_energie"], "D")
        self.assertEqual(resumes[0]["path"].name, "MTP 0034")

    def test_tous_les_dossiers_avec_resume_minimal(self):
        for i in range(35):
            _creer_dossier(self.root / "2026", f"MTP {i:04d}", 1000 + i, dpe=i != 0)
        ancien = self.root / "2026" / "MTP 0001"
        (ancien / "2675E0113306A.xml").write_bytes(b"<dpe/>")
        with mock.patch.object(liciel, "parse_dpe_summary") as complet:
            resumes = liciel.dossiers_avec_resume(
                str(self.root), limit=None, resume_dossiers=0
            )
        self.assertEqual(len(resumes), 35)
        self.assertEqual(complet.call_count, 0)
        par_nom = {r["dossier"]: r for r in resumes}
        self.assertEqual(par_nom["MTP 0001"]["numero_ademe"], "2675E0113306A")
        self.assertEqual(par_nom["MTP 0002"]["numero_ademe"], "—")
        self.assertFalse(par_nom["MTP 0000"]["has_dpe"])
        self.assertTrue(par_nom["MTP 0002"]["has_dpe"])


if __name__ == "__main__":
    unittest.main()
