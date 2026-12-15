import copy
import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import ademe_expertec

FIXTURES = Path(__file__).parent / "fixtures" / "expertec"
_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


def _sauvegarde() -> dict:
    """Sauvegarde EXPERTEC anonymisée (dossier de test) : blocs administratif et logement."""
    return json.loads((FIXTURES / "sauvegarde.json").read_text(encoding="utf-8"))


def _feuilles(element: ET.Element, chemin: str) -> list[tuple[str, str | None]]:
    """Feuilles de l'arbre dans l'ordre du document : (chemin, texte ou None si nil)."""
    enfants = list(element)
    if not enfants:
        nul = element.get(_NIL) == "true"
        return [(chemin, None if nul else (element.text or "").strip())]
    return [f for e in enfants for f in _feuilles(e, f"{chemin}/{e.tag}")]


def _meme_valeur(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a is b
    try:
        proches = abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
    except ValueError:
        return a == b
    # Même forme d'écriture : « 3 » et « 3.0 » ne sont pas équivalents pour
    # un lecteur qui attend un entier.
    return proches and ("." in a) == ("." in b)


class TestConversionExpertec(unittest.TestCase):
    def setUp(self):
        self.sauvegarde = _sauvegarde()

    def _convertir(self, sauvegarde: dict | None = None) -> tuple[ET.Element, dict]:
        s = sauvegarde or self.sauvegarde
        data, rapport = ademe_expertec.build(s["administratif"], s["logement"])
        return ET.fromstring(data), rapport

    def test_identique_au_xml_genere_par_expertec(self):
        # xml_expertec.xml : XML qu'EXPERTEC a lui-même écrit pour cette
        # sauvegarde (racine <Dpe>, blocs <Administratif> et <Logement>).
        attendu = ET.parse(FIXTURES / "xml_expertec.xml").getroot()
        obtenu, rapport = self._convertir()
        feuilles_attendues = [
            f for bloc in attendu for f in _feuilles(bloc, bloc.tag.lower())
        ]
        feuilles_obtenues = [f for bloc in obtenu for f in _feuilles(bloc, bloc.tag)]
        self.assertEqual(
            [c for c, _ in feuilles_obtenues], [c for c, _ in feuilles_attendues]
        )
        for (chemin, a), (_, b) in zip(feuilles_obtenues, feuilles_attendues):
            self.assertTrue(_meme_valeur(a, b), f"{chemin} : {a!r} != {b!r}")
        self.assertEqual(rapport["valeurs_non_converties"], [])

    def test_racine_au_modele_ademe(self):
        obtenu, _ = self._convertir()
        self.assertEqual(obtenu.tag, "dpe")
        self.assertEqual([e.tag for e in obtenu], ["administratif", "logement"])
        self.assertEqual(obtenu.findtext("administratif/enum_version_id"), "2.6")

    def test_dates_reduites_au_jour(self):
        obtenu, _ = self._convertir()
        self.assertEqual(
            obtenu.findtext("administratif/date_visite_diagnostiqueur"), "2026-11-04"
        )
        appel = obtenu.findtext(".//adresse_bien/ban_date_appel")
        self.assertRegex(appel, r"^\d{4}-\d{2}-\d{2}$")

    def test_nombre_entier_sans_decimale(self):
        s = copy.deepcopy(self.sauvegarde)
        general = s["logement"]["caracteristique_generale"]
        general["nombre_niveau_logement"] = 3.0
        general["hsp"] = 2.75
        obtenu, _ = self._convertir(s)
        self.assertEqual(obtenu.findtext(".//nombre_niveau_logement"), "3")
        self.assertEqual(obtenu.findtext(".//caracteristique_generale/hsp"), "2.75")

    def test_type_ban_traduit(self):
        s = copy.deepcopy(self.sauvegarde)
        adresses = s["administratif"]["geolocalisation"]["adresses"]
        adresses["adresse_bien"]["ban_type"] = 1
        obtenu, _ = self._convertir(s)
        self.assertEqual(obtenu.findtext(".//adresse_bien/ban_type"), "street")

    def test_champ_non_renseigne_omis(self):
        s = copy.deepcopy(self.sauvegarde)
        general = s["logement"]["caracteristique_generale"]
        general["hsp"] = 2.5
        general["hspSpecified"] = False
        obtenu, _ = self._convertir(s)
        self.assertIsNone(obtenu.find("logement/caracteristique_generale/hsp"))
        self.assertFalse([e.tag for e in obtenu.iter() if e.tag.endswith("Specified")])

    def test_valeur_nulle_marquee_nil(self):
        obtenu, _ = self._convertir()
        self.assertEqual(obtenu.find("administratif/dpe_a_remplacer").get(_NIL), "true")

    def test_cles_absentes_du_xml_expertec(self):
        obtenu, _ = self._convertir()
        tags = {e.tag for e in obtenu.iter()}
        self.assertNotIn("invar_logement", tags)
        self.assertNotIn("paroi_ancienne", tags)
        baie = obtenu.find(".//baie_vitree")
        self.assertEqual(baie[-1].tag, "baie_vitree_double_fenetre")

    def test_version_inconnue_signalee(self):
        s = copy.deepcopy(self.sauvegarde)
        s["administratif"]["enum_version_id"] = 42
        obtenu, rapport = self._convertir(s)
        self.assertEqual(rapport["valeurs_non_converties"], ["enum_version_id=42"])
        self.assertEqual(obtenu.find("administratif/enum_version_id").get(_NIL), "true")

    def test_liste_hors_collection_refusee(self):
        with self.assertRaises(ademe_expertec.ConversionError):
            ademe_expertec.build({"mur": [{}]}, {})


if __name__ == "__main__":
    unittest.main()
