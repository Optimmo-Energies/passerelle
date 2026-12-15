"""
Accès en lecture à la base d'EXPERTEC Pro (Office Expert).

EXPERTEC range ses données dans une base Access, `Database\\Expertec.mdb`
sous son dossier d'installation (`C:\\OfficeExpert.NET`). Le seul pilote
Access présent sur tous les postes est Jet 4.0, en 32 bits : la Passerelle,
en 64 bits, ne peut pas le charger. La lecture passe donc par le PowerShell
32 bits de Windows, qui exécute une requête et renvoie les lignes en JSON.

La base est ouverte en lecture partagée (`Mode=Share Deny None`) : EXPERTEC
peut rester ouvert. Seules les tables `DPE_history` et `DPE` sont lues.
"""

import base64
import json
import os
import subprocess
import zlib
from pathlib import Path

import config

DEFAULT_ROOT = r"C:\OfficeExpert.NET"
_MARQUEURS = (
    Path("Applications") / "Expertec2008.exe",
    Path("Applications") / "expertec.ini",
    Path("Database") / "Expertec.mdb",
)
_INI = Path("Applications") / "expertec.ini"
_BASE_PAR_DEFAUT = Path("Database") / "Expertec.mdb"
_TIMEOUT_SECONDES = 90

# Colonnes de DPE_history hors blocs JSON :
#   id              identifiant de la sauvegarde (croissant)
#   id_mission      identifiant de la mission EXPERTEC
#   num_mission     numéro de dossier saisi par le diagnostiqueur
#   date_sauvegarde date du calcul
#   consommation    consommation 5 usages en kWh ep/m².an
#   ges             émissions en kg CO2/m².an
#   date_token      date de publication à l'ADEME, vide tant que non publié
_COLONNES_INDEX = (
    "id, id_mission, num_mission, date_sauvegarde, consommation, ges, date_token"
)
# administratif, logement : blocs JSON du DPE, compressés (voir decode_bloc).
_COLONNES_BLOCS = _COLONNES_INDEX + ", administratif, logement"

_SCRIPT_LECTURE = r"""param([string]$Base, [string]$Requete)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
try {
    $c = New-Object Data.OleDb.OleDbConnection("Provider=Microsoft.Jet.OLEDB.4.0;Data Source=$Base;Mode=Share Deny None")
    $c.Open()
    $cmd = $c.CreateCommand(); $cmd.CommandText = $Requete
    $r = $cmd.ExecuteReader()
    while ($r.Read()) {
        $o = [ordered]@{}
        for ($i = 0; $i -lt $r.FieldCount; $i++) {
            $v = $r.GetValue($i)
            if ($v -is [DBNull]) { $v = $null } elseif ($v -is [datetime]) { $v = $v.ToString('s') }
            $o[$r.GetName($i)] = $v
        }
        [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress))
    }
    $r.Close(); $c.Close()
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


class ExpertecError(RuntimeError):
    """EXPERTEC est introuvable ou sa base est illisible."""


def is_expertec_root(path: str) -> bool:
    """Vrai si `path` est un dossier d'installation d'EXPERTEC."""
    if not path:
        return False
    root = Path(path)
    return root.is_dir() and any((root / m).exists() for m in _MARQUEURS)


def find_root(configured: str = "") -> str | None:
    """Dossier d'installation d'EXPERTEC : celui configuré, sinon l'emplacement standard."""
    for candidate in (configured, DEFAULT_ROOT):
        if is_expertec_root(candidate):
            return str(Path(candidate))
    return None


def read_ini(root: str) -> dict:
    """Réglages de `expertec.ini`, à plat : {"section.clé": valeur}."""
    try:
        lignes = (Path(root) / _INI).read_text(encoding="cp1252").splitlines()
    except OSError:
        return {}
    reglages, section = {}, ""
    for ligne in lignes:
        ligne = ligne.strip()
        if ligne.startswith("[") and ligne.endswith("]"):
            section = ligne[1:-1].strip().lower()
        elif "=" in ligne:
            cle, _, valeur = ligne.partition("=")
            reglages[f"{section}.{cle.strip().lower()}"] = valeur.strip()
    return reglages


def database_path(root: str) -> Path:
    """
    Fichier de base Access d'EXPERTEC. Lève ExpertecError si EXPERTEC est
    réglé sur SQL Server (non pris en charge) ou si le fichier est absent.
    """
    reglages = read_ini(root)
    type_base = reglages.get("config.typebase", "Access")
    if type_base.lower() != "access":
        raise ExpertecError(
            f"EXPERTEC est configuré sur une base « {type_base} ». "
            "La Passerelle ne lit que le mode Access : contactez Optimmo."
        )
    declare = reglages.get("config.database_locale", "").rstrip(";").strip()
    base = Path(declare) if declare else Path(root) / _BASE_PAR_DEFAUT
    if not base.is_file():
        base = Path(root) / _BASE_PAR_DEFAUT
    if not base.is_file():
        raise ExpertecError(f"Base EXPERTEC introuvable : {base}")
    return base


def powershell_32() -> Path:
    """PowerShell 32 bits de Windows (le seul à charger le pilote Jet 4.0)."""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    for dossier in ("SysWOW64", "System32"):
        exe = windir / dossier / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if exe.is_file():
            return exe
    raise ExpertecError("PowerShell est introuvable sur ce poste.")


def script_path() -> Path:
    """Écrit (si besoin) le script de lecture dans le dossier de configuration."""
    path = config.CONFIG_FILE.parent / "expertec_lecture.ps1"
    try:
        if path.read_text(encoding="utf-8") == _SCRIPT_LECTURE:
            return path
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_SCRIPT_LECTURE, encoding="utf-8")
    return path


def run_query(base: Path, sql: str) -> str:
    """Exécute `sql` sur la base et renvoie la sortie brute (une ligne JSON par ligne lue)."""
    commande = [
        str(powershell_32()),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path()),
        "-Base",
        str(base),
        "-Requete",
        sql,
    ]
    try:
        done = subprocess.run(
            commande,
            capture_output=True,
            # Sans console (exécutable fenêtré), l'entrée standard héritée est
            # invalide : on la ferme explicitement.
            stdin=subprocess.DEVNULL,
            timeout=_TIMEOUT_SECONDES,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ExpertecError("La base EXPERTEC ne répond pas (délai dépassé).")
    except OSError as e:
        raise ExpertecError(f"Lecture de la base EXPERTEC impossible : {e}")
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ExpertecError(
            "Lecture de la base EXPERTEC impossible : "
            + (detail[0] if detail else f"code {done.returncode}")
        )
    return done.stdout.decode("utf-8", "replace")


def query(base: Path, sql: str) -> list[dict]:
    """Lignes renvoyées par `sql`, une par dictionnaire {colonne: valeur}."""
    lignes = []
    for brut in run_query(base, sql).splitlines():
        brut = brut.strip().lstrip("\ufeff")
        if brut:
            lignes.append(json.loads(brut))
    return lignes


def decode_bloc(texte: str | None) -> dict:
    """
    Décode un bloc JSON d'EXPERTEC : base64 d'un flux Deflate brut contenant
    du JSON en UTF-8. Un bloc vide donne un dictionnaire vide.
    """
    if not texte:
        return {}
    try:
        brut = zlib.decompress(base64.b64decode(texte), -zlib.MAX_WBITS)
        return json.loads(brut.decode("utf-8-sig"))
    except (ValueError, zlib.error) as e:
        raise ExpertecError(f"Bloc DPE EXPERTEC illisible : {e}")


def _liste_ids(ids) -> str:
    return ", ".join(str(int(i)) for i in ids)


def history_index(base: Path) -> list[dict]:
    """Toutes les sauvegardes de DPE, de la plus récente à la plus ancienne, sans les blocs."""
    return query(base, f"SELECT {_COLONNES_INDEX} FROM [DPE_history] ORDER BY id DESC")


def history_rows(base: Path, ids: list[int]) -> list[dict]:
    """Sauvegardes `ids` avec leurs blocs `administratif` et `logement` décodés."""
    if not ids:
        return []
    lignes = query(
        base,
        f"SELECT {_COLONNES_BLOCS} FROM [DPE_history] "
        f"WHERE id IN ({_liste_ids(ids)}) ORDER BY id DESC",
    )
    for ligne in lignes:
        ligne["administratif"] = decode_bloc(ligne.get("administratif"))
        ligne["logement"] = decode_bloc(ligne.get("logement"))
    return lignes


def latest_history_row(base: Path, id_mission: int) -> dict | None:
    """Dernière sauvegarde de la mission, blocs décodés, ou None."""
    lignes = query(
        base,
        f"SELECT TOP 1 id FROM [DPE_history] "
        f"WHERE id_mission = {int(id_mission)} ORDER BY id DESC",
    )
    if not lignes:
        return None
    return history_rows(base, [lignes[0]["id"]])[0]


def numeros_ademe(base: Path, id_missions: list[int]) -> dict[int, str]:
    """N° ADEME enregistré dans la table DPE, par mission (missions sans numéro omises)."""
    if not id_missions:
        return {}
    # DPE.id_mission : mission EXPERTEC ; DPE.num_ademe : n° attribué par l'ADEME.
    lignes = query(
        base,
        "SELECT id_mission, num_ademe FROM [DPE] "
        f"WHERE id_mission IN ({_liste_ids(id_missions)})",
    )
    return {
        int(l["id_mission"]): str(l["num_ademe"]).strip()
        for l in lignes
        if l.get("num_ademe")
    }
