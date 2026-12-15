"""
XML DPE au format ADEME à partir d'une sauvegarde EXPERTEC Pro.

À chaque calcul, EXPERTEC enregistre le DPE dans sa table `DPE_history` sous
la forme de deux blocs JSON, `administratif` et `logement`, dont les clés sont
les noms d'éléments du modèle ADEME. La conversion est donc mécanique ; elle
reproduit le XML qu'EXPERTEC génère lui-même à la télétransmission.

Règles de conversion :
- une clé `xSpecified` à faux retire l'élément `x` ; ces clés ne sont pas émises ;
- une valeur nulle devient un élément `xsi:nil="true"` ;
- une liste `x_collection` devient un élément `x_collection` d'éléments `x` ;
- `enum_version_id` et `ban_type` sont des rangs d'énumération à traduire ;
- les dates sont réduites au jour.
"""

import xml.etree.ElementTree as ET

_XSI = "http://www.w3.org/2001/XMLSchema-instance"
_XSD = "http://www.w3.org/2001/XMLSchema"
_NIL = f"{{{_XSI}}}nil"
ET.register_namespace("xsi", _XSI)
ET.register_namespace("xsd", _XSD)

# Attribut `version` de la racine <dpe> tel qu'EXPERTEC l'écrit.
VERSION_RACINE = "0.1.0"

# Rang de l'énumération EXPERTEC → valeur ADEME.
VERSIONS_MODELE = ("1", "1.1", "2", "2.1", "2.2", "2.3", "2.4", "2.5", "2.6")
TYPES_BAN = ("housenumber", "street", "municipality")
ENUMERATIONS = {"enum_version_id": VERSIONS_MODELE, "ban_type": TYPES_BAN}

# Clés présentes dans le JSON mais qu'EXPERTEC n'écrit pas dans son XML.
CLES_IGNOREES = frozenset({"invar_logement", "paroi_ancienne"})

# Éléments qu'EXPERTEC ajoute, vides, à la fin d'un élément parent.
ELEMENTS_AJOUTES = {"baie_vitree": ("baie_vitree_double_fenetre",)}

_SUFFIXE_COLLECTION = "_collection"
_SUFFIXE_PRESENCE = "Specified"


class ConversionError(ValueError):
    """Le JSON EXPERTEC ne peut pas être converti en XML ADEME."""


def _est_date(cle: str) -> bool:
    return cle.startswith("date_") or cle.endswith("_date_appel")


def _nombre(valeur: float) -> str:
    """Nombre au format d'EXPERTEC : sans décimale quand la valeur est entière."""
    if valeur.is_integer() and abs(valeur) < 1e15:
        return str(int(valeur))
    return repr(valeur)


def _texte(cle: str, valeur, rapport: dict) -> str | None:
    """
    Texte XML d'une valeur simple, ou None quand elle n'a pas de traduction
    (rang d'énumération inconnu, consigné dans `rapport`).
    """
    if cle in ENUMERATIONS:
        valeurs = ENUMERATIONS[cle]
        if isinstance(valeur, int) and 0 <= valeur < len(valeurs):
            return valeurs[valeur]
        rapport["valeurs_non_converties"].append(f"{cle}={valeur}")
        return None
    if isinstance(valeur, bool):
        return "true" if valeur else "false"
    if isinstance(valeur, float):
        return _nombre(valeur)
    texte = str(valeur)
    return texte[:10] if _est_date(cle) else texte


def _element_present(parent: dict, cle: str) -> bool:
    """Vrai si la clé `cle` de `parent` doit produire un élément XML."""
    if cle.endswith(_SUFFIXE_PRESENCE) or cle in CLES_IGNOREES:
        return False
    return parent.get(cle + _SUFFIXE_PRESENCE) is not False


def _nom_enfant(cle: str) -> str:
    if not cle.endswith(_SUFFIXE_COLLECTION):
        raise ConversionError(f"Liste inattendue hors collection : {cle}")
    return cle[: -len(_SUFFIXE_COLLECTION)]


def _ajouter(parent: ET.Element, cle: str, valeur, rapport: dict) -> None:
    """Ajoute à `parent` l'élément `cle` et sa descendance."""
    element = ET.SubElement(parent, cle)
    if valeur is None:
        element.set(_NIL, "true")
    elif isinstance(valeur, dict):
        _remplir(element, valeur, rapport)
    elif isinstance(valeur, list):
        enfant = _nom_enfant(cle)
        for item in valeur:
            _ajouter(element, enfant, item, rapport)
    else:
        texte = _texte(cle, valeur, rapport)
        if texte is None:
            element.set(_NIL, "true")
        else:
            element.text = texte


def _remplir(element: ET.Element, contenu: dict, rapport: dict) -> None:
    """Émet les enfants de `element` dans l'ordre des clés du JSON."""
    for cle, valeur in contenu.items():
        if _element_present(contenu, cle):
            _ajouter(element, cle, valeur, rapport)
    for cle in ELEMENTS_AJOUTES.get(element.tag, ()):
        if cle not in contenu:
            ET.SubElement(element, cle).set(_NIL, "true")


def to_element(administratif: dict, logement: dict) -> tuple[ET.Element, dict]:
    """
    Arbre XML `<dpe>` d'une sauvegarde EXPERTEC et rapport de conversion.

    Le rapport liste dans `valeurs_non_converties` les rangs d'énumération
    inconnus, émis vides.
    """
    if not isinstance(administratif, dict) or not isinstance(logement, dict):
        raise ConversionError("Blocs administratif et logement attendus.")
    rapport = {
        "source": "Sauvegarde EXPERTEC (DPE_history)",
        "valeurs_non_converties": [],
    }
    racine = ET.Element("dpe", {"version": VERSION_RACINE})
    _ajouter(racine, "administratif", administratif, rapport)
    _ajouter(racine, "logement", logement, rapport)
    return racine, rapport


def build(administratif: dict, logement: dict) -> tuple[bytes, dict]:
    """XML ADEME encodé en UTF-8 (avec déclaration) et rapport de conversion."""
    racine, rapport = to_element(administratif, logement)
    ET.indent(racine, space="  ")
    data = ET.tostring(racine, encoding="utf-8", xml_declaration=True)
    return data, rapport
