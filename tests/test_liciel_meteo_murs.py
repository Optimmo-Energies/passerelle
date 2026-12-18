import unittest

import ademe_rebuild


class _Ctx:
    """Tables LICIEL réduites aux champs lus par build_meteo et build_murs."""

    def __init__(self, general: dict | None = None, resultats: dict | None = None):
        self.general = general or {}
        self.resultats = resultats or {}

    def g(self, key: str, default: str = "") -> str:
        return self.general.get(key, default)

    def r(self, key: str, default: str = "") -> str:
        return self.resultats.get(key, default)


def _classe(general: dict, resultats: dict | None = None) -> str:
    meteo = ademe_rebuild.build_meteo(_Ctx(general, resultats))
    return meteo.findtext("enum_classe_altitude_id")


def _mur(orientation: str, surface: str = "44") -> dict:
    return {
        "Clef": "2026_07_22_177664400724313",
        "Elements_nom": "Mur Nord, Ouest",
        "Descriptions": "Mur en briques pleines",
        "Surface_Actuel": surface,
        "XML_Actuel/Calcul_Composant_xml/enum_orientation_id": orientation,
    }


def _valeurs(mur, tag: str) -> str:
    return mur.findtext(f"donnee_entree/{tag}")


class TestClasseAltitude(unittest.TestCase):
    def test_index_du_menu_entre_1_et_3_conserve(self):
        self.assertEqual(_classe({"CmbAltitude_index": "2"}), "2")

    def test_altitude_en_metres_convertie_en_classe(self):
        general = {"CmbAltitude_index": "4", "CmbAltitude_valeur": "30"}
        self.assertEqual(_classe(general, {"Bien_Altitude": "30"}), "1")
        self.assertEqual(_classe(general, {"Bien_Altitude": "650"}), "2")
        self.assertEqual(_classe(general, {"Bien_Altitude": "1200"}), "3")

    def test_altitude_lue_dans_le_menu_si_absente_des_resultats(self):
        general = {"CmbAltitude_index": "4", "CmbAltitude_valeur": "850"}
        self.assertEqual(_classe(general), "3")

    def test_altitude_absente_classe_1(self):
        self.assertEqual(_classe({"CmbAltitude_index": "-1"}), "1")
        self.assertEqual(_classe({}), "1")


class TestMursMultiOrientation(unittest.TestCase):
    def test_mur_une_orientation_inchange(self):
        murs = ademe_rebuild.build_murs(_Ctx(), _mur("3"))
        self.assertEqual(len(murs), 1)
        self.assertEqual(_valeurs(murs[0], "enum_orientation_id"), "3")
        self.assertEqual(_valeurs(murs[0], "surface_paroi_opaque"), "44")
        self.assertEqual(_valeurs(murs[0], "reference"), "2026_07_22_177664400724313")
        self.assertNotIn("(p1)", _valeurs(murs[0], "description"))

    def test_mur_deux_orientations_decoupe_comme_liciel(self):
        murs = ademe_rebuild.build_murs(_Ctx(), _mur("2,4"))
        self.assertEqual([_valeurs(m, "enum_orientation_id") for m in murs], ["2", "4"])
        self.assertEqual(
            [_valeurs(m, "surface_paroi_totale") for m in murs], ["22", "22"]
        )
        self.assertEqual(
            [_valeurs(m, "surface_paroi_opaque") for m in murs], ["22", "22"]
        )
        self.assertEqual(
            [_valeurs(m, "reference") for m in murs],
            ["2026_07_22_177664400724313", "2026_07_22_177664400724313(p2)"],
        )
        self.assertEqual(
            _valeurs(murs[1], "description"),
            "Mur Nord, Ouest (p2) - Mur en briques pleines",
        )

    def test_mur_trois_orientations_surface_arrondie(self):
        murs = ademe_rebuild.build_murs(_Ctx(), _mur("1,3,4", "50"))
        self.assertEqual(
            [_valeurs(m, "enum_orientation_id") for m in murs], ["1", "3", "4"]
        )
        self.assertEqual({_valeurs(m, "surface_paroi_opaque") for m in murs}, {"16.67"})


if __name__ == "__main__":
    unittest.main()
