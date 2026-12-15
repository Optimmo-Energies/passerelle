import base64
import json
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import diag_setup
import expertec
import expertec_db

FIXTURES = Path(__file__).parent / "fixtures" / "expertec"


def _encoder(contenu: dict) -> str:
    """Encode un bloc comme EXPERTEC : JSON, Deflate brut, base64."""
    compresseur = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    brut = compresseur.compress(json.dumps(contenu).encode("utf-8"))
    return base64.b64encode(brut + compresseur.flush()).decode("ascii")


def _ligne(id_: int, id_mission: int, date_token=None, **blocs) -> dict:
    """Ligne de DPE_history telle que renvoyée par expertec_db (blocs décodés)."""
    return {
        "id": id_,
        "id_mission": id_mission,
        "num_mission": f"M{id_mission}",
        "date_sauvegarde": "2026-11-05T14:51:31",
        "consommation": 216.15,
        "ges": 8.27,
        "date_token": date_token,
        "administratif": blocs.get("administratif", {}),
        "logement": blocs.get("logement", {}),
    }


def _installer(root: Path, ini: str = "") -> None:
    """Installation EXPERTEC minimale : exécutable, base vide, expertec.ini."""
    (root / "Applications").mkdir(parents=True)
    (root / "Database").mkdir()
    (root / "Applications" / "Expertec2008.exe").write_bytes(b"")
    (root / "Database" / "Expertec.mdb").write_bytes(b"")
    (root / "Applications" / "expertec.ini").write_text(ini, encoding="cp1252")


class TestBlocs(unittest.TestCase):
    def test_decodage_d_un_bloc(self):
        contenu = {"nom_proprietaire": "Propriétaire Test", "valeur": 1.5}
        self.assertEqual(expertec_db.decode_bloc(_encoder(contenu)), contenu)

    def test_bloc_vide(self):
        self.assertEqual(expertec_db.decode_bloc(None), {})
        self.assertEqual(expertec_db.decode_bloc(""), {})

    def test_bloc_illisible(self):
        with self.assertRaises(expertec_db.ExpertecError):
            expertec_db.decode_bloc("pas du base64 compressé")


class TestInstallation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "OfficeExpert.NET"

    def test_dossier_reconnu(self):
        _installer(self.root)
        self.assertTrue(expertec_db.is_expertec_root(str(self.root)))
        self.assertEqual(expertec_db.find_root(str(self.root)), str(self.root))
        self.assertTrue(diag_setup.expertec_present({"expertec_root": str(self.root)}))

    def test_dossier_quelconque_refuse(self):
        self.root.mkdir(parents=True)
        self.assertFalse(expertec_db.is_expertec_root(str(self.root)))
        self.assertFalse(expertec_db.is_expertec_root(""))

    def test_dossier_parent_classe_expertec(self):
        _installer(self.root)
        self.assertEqual(
            diag_setup.classify_dir(str(self.root.parent)), ("expertec", str(self.root))
        )

    def test_base_par_defaut(self):
        _installer(self.root, "[Config]\ntypeBase=Access\n")
        self.assertEqual(
            expertec_db.database_path(str(self.root)),
            self.root / "Database" / "Expertec.mdb",
        )

    def test_base_declaree_dans_le_ini(self):
        autre = self.root.parent / "ailleurs.mdb"
        _installer(self.root, f"[Config]\ntypeBase=Access\nDatabase_locale={autre}\n")
        autre.write_bytes(b"")
        self.assertEqual(expertec_db.database_path(str(self.root)), autre)

    def test_mode_sql_server_refuse(self):
        _installer(self.root, "[Config]\ntypeBase=SQL\n")
        with self.assertRaisesRegex(expertec_db.ExpertecError, "SQL"):
            expertec_db.database_path(str(self.root))

    def test_base_absente(self):
        _installer(self.root)
        (self.root / "Database" / "Expertec.mdb").unlink()
        with self.assertRaisesRegex(expertec_db.ExpertecError, "introuvable"):
            expertec_db.database_path(str(self.root))


class TestRequetes(unittest.TestCase):
    def test_lignes_json_lues(self):
        sortie = '﻿{"id":2,"num_mission":"é"}\r\n\r\n{"id":1,"num_mission":null}\r\n'
        with mock.patch.object(expertec_db, "run_query", return_value=sortie):
            lignes = expertec_db.query(Path("base.mdb"), "SELECT 1")
        self.assertEqual(
            lignes, [{"id": 2, "num_mission": "é"}, {"id": 1, "num_mission": None}]
        )

    def test_blocs_decodes(self):
        brut = [{"id": 5, "administratif": _encoder({"a": 1}), "logement": None}]
        with mock.patch.object(expertec_db, "query", return_value=brut) as q:
            lignes = expertec_db.history_rows(Path("base.mdb"), [5])
        self.assertEqual(lignes[0]["administratif"], {"a": 1})
        self.assertEqual(lignes[0]["logement"], {})
        self.assertIn("WHERE id IN (5)", q.call_args.args[1])

    def test_identifiants_non_numeriques_refuses(self):
        with self.assertRaises(ValueError):
            expertec_db.history_rows(Path("base.mdb"), ["1; DROP TABLE DPE"])

    def test_numeros_ademe_par_mission(self):
        brut = [
            {"id_mission": 7, "num_ademe": " 2600E0000001A "},
            {"id_mission": 8, "num_ademe": None},
        ]
        with mock.patch.object(expertec_db, "query", return_value=brut):
            numeros = expertec_db.numeros_ademe(Path("base.mdb"), [7, 8])
        self.assertEqual(numeros, {7: "2600E0000001A"})


class TestResume(unittest.TestCase):
    def setUp(self):
        self.blocs = json.loads(
            (FIXTURES / "sauvegarde.json").read_text(encoding="utf-8")
        )

    def test_derniere_sauvegarde_par_mission(self):
        index = [_ligne(9, 2), _ligne(8, 1), _ligne(7, 2), _ligne(6, 1)]
        self.assertEqual(
            [l["id"] for l in expertec.latest_per_mission(index)], [9, 8]
        )

    def test_resume_d_un_dpe_publie(self):
        ligne = _ligne(349, 6923, date_token="2026-11-05T14:52:00", **self.blocs)
        resume = expertec.parse_dpe_summary(ligne, "2600E0000001A")
        self.assertEqual(resume["source"], "Expertec")
        self.assertEqual(resume["dossier"], "M6923")
        self.assertEqual(resume["donneur_ordre"], "Proprietaire Test")
        self.assertEqual(resume["adresse"], "1 rue de l'Exemple 75001 PARIS")
        self.assertEqual((resume["classe_energie"], resume["classe_co2"]), ("D", "B"))
        self.assertEqual(resume["consommation"], "216.15")
        self.assertEqual(resume["surface"], "30.11")
        self.assertEqual(resume["cout_annuel"], "807")
        self.assertEqual(resume["annee_construction"], "1945")
        self.assertEqual(resume["numero_ademe"], "2600E0000001A")
        self.assertTrue(resume["calcul_effectue"])
        self.assertTrue(resume["expertec"]["publie_ademe"])

    def test_numero_ademe_ignore_tant_que_non_publie(self):
        # La table DPE garde le n° de la publication précédente : il ne
        # désigne pas la sauvegarde en cours.
        resume = expertec.parse_dpe_summary(
            _ligne(350, 6923, **self.blocs), "2600E0000001A"
        )
        self.assertEqual(resume["numero_ademe"], "—")
        self.assertFalse(resume["expertec"]["publie_ademe"])

    def test_dpe_sans_resultat_de_calcul(self):
        resume = expertec.parse_dpe_summary(_ligne(1, 1))
        self.assertFalse(resume["calcul_effectue"])
        self.assertEqual(resume["classe_energie"], "—")
        self.assertEqual(resume["adresse"], "—")

    def test_mission_sans_paroi_non_exploitable(self):
        logement = self.blocs["logement"]
        logement["sortie"]["deperdition"]["deperdition_enveloppe"] = 0.0
        self.assertFalse(expertec.calcul_effectue(logement))

    def test_liste_des_dpe_recents(self):
        index = [_ligne(9, 2), _ligne(8, 1), _ligne(7, 2)]
        with mock.patch.object(
            expertec_db, "history_index", return_value=index
        ), mock.patch.object(
            expertec_db, "history_rows", side_effect=lambda base, ids: [
                l for l in index if l["id"] in ids
            ]
        ) as rows, mock.patch.object(expertec_db, "numeros_ademe", return_value={}):
            resumes = expertec.dossiers_avec_resume(Path("base.mdb"), limit=1)
        self.assertEqual(rows.call_args.args[1], [9])
        self.assertEqual([r["path"] for r in resumes], ["EXPERTEC:2"])
        self.assertTrue(resumes[0]["has_dpe"])

    def test_mission_sans_dpe(self):
        with mock.patch.object(expertec_db, "latest_history_row", return_value=None):
            with self.assertRaises(expertec.ExpertecError):
                expertec.read_dpe(Path("base.mdb"), 12)


if __name__ == "__main__":
    unittest.main()
