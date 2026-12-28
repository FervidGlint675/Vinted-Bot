"""Avvisa su Telegram quando su Vinted Italia esce un computer economico."""
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import requests

# --- Impostazioni che puoi cambiare ---
PREZZO_MIN = 10
PREZZO_MAX = 60
RICERCHE = ["laptop", "notebook", "pc portatile", "macbook"]

# --- Segreti: arrivano dalle variabili d'ambiente, mai dal codice ---
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

SITO = "https://www.vinted.it"
FILE_STATO = Path("stato.json")

COMPUTER = re.compile(
    r"\b(laptop|notebook|macbook|chromebook|thinkpad|ideapad|vivobook|netbook|ultrabook"
    r"|(pc|computer) portatile|portatile (pc|computer|hp|asus|acer|lenovo|dell|toshiba))\b")
# "pc" e "computer" da soli non bastano: serve anche un indizio
GENERICO = re.compile(r"\b(pc|computer)\b")
INDIZIO = re.compile(
    r"\b(hp|asus|acer|lenovo|dell|toshiba|fujitsu|samsung|msi|apple|intel|amd|ryzen"
    r"|i[3579]|celeron|pentium|ssd|\d+ ?gb|windows|fisso)\b")
GUASTO = re.compile(
    r"\b(rott[oaie]|guast[oaie]|ricambi?o?|difettos[oaie]|dannegg\w+|non funzion\w+"
    r"|non si accende|non parte|da (riparare|sistemare|aggiustare)|malfunzionant[ei]"
    r"|pezzi|schermo (rotto|crepato)|bloccato|icloud"
    r"|defekt|broken|for parts|not working|pour pi[eè]ces|hors service|no funciona"
    r"|senza (hard disk|hdd|ssd|ram|schermo|batteria))\b")
SCARTA = re.compile(
    r"\b(sol[oa] (la |il |lo )?(scatol\w+|custodia|caricat\w+|box)|scatola vuota|empty box"
    r"|(laptop|notebook|macbook) (bag|case|sleeve|stand|cover|charger|backpack)"
    r"|per (il |lo )?(pc|laptop|notebook|macbook|computer|portatile)"
    r"|porta ?(pc|laptop|notebook|computer|macbook)"
    r"|giocattolo|bambin[oi]|clementoni|vtech|lisciani|quaderno|taccuino|moleskine|agenda)\b")
ACCESSORIO = re.compile(
    r"\b(borsa|borsetta|custodia|cover|zaino|valigetta|caricat\w+|caricabatter\w+|alimentatore"
    r"|batteria|tastiera|mouse|supporto|base|scatola|box|case|sleeve|schermo|display|ram"
    r"|hard disk|cavo|adattatore|dock\w*|stand|adesiv\w+|sticker\w*|gioco|giochi|cd|dvd"
    r"|libro|webcam|cuffie|monitor|ventola|charger|housse|pochette|tracolla)\b")


class Bloccato(Exception):
    """Vinted ha rifiutato la richiesta: ci fermiamo e aspettiamo."""


def titolo_valido(titolo):
    t = " ".join(titolo.lower().split())
    trovato = COMPUTER.search(t)
    if not trovato and INDIZIO.search(t):
        trovato = GENERICO.search(t)
    if not trovato or GUASTO.search(t) or SCARTA.search(t):
        return False
    # "Borsa laptop" no, "Laptop HP con borsa" si'
    accessorio = ACCESSORIO.search(t)
    return not (accessorio and accessorio.start() < trovato.start())


def leggi_prezzo(annuncio, campo="price"):
    valore = annuncio.get(campo)
    if isinstance(valore, dict):
        valore = valore.get("amount")
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def carica_stato():
    if FILE_STATO.exists():
        return json.loads(FILE_STATO.read_text())
    return {"visti": [], "avviato": False, "pausa_fino": 0, "blocchi": 0}


def salva_stato(stato):
    stato["visti"] = stato["visti"][-3000:]
    FILE_STATO.write_text(json.dumps(stato))


def telegram(testo):
    """Invia un messaggio. Gli errori non mostrano mai il token."""
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": testo}, timeout=20)
    except requests.RequestException as e:
        print("Telegram non raggiungibile:", type(e).__name__)
        return False
    if r.status_code != 200:
        print("Telegram ha risposto con errore", r.status_code)
        return False
    return True


def scarica(sessione, url, **parametri):
    r = sessione.get(url, params=parametri, timeout=20)
    if r.status_code in (401, 403, 429):
        raise Bloccato(f"codice {r.status_code}")
    r.raise_for_status()
    return r


def cerca_annunci():
    """Restituisce (annunci, motivo del blocco oppure None)."""
    trovati = {}
    with requests.Session() as s:
        s.headers.update({"User-Agent": "vinted-bot-personale/1.0",
                          "Accept-Language": "it-IT,it;q=0.9"})
        try:
            scarica(s, SITO + "/")
            for testo in RICERCHE:
                time.sleep(random.uniform(3, 6))
                r = scarica(s, SITO + "/api/v2/catalog/items",
                            search_text=testo, price_from=PREZZO_MIN,
                            price_to=PREZZO_MAX, currency="EUR",
                            order="newest_first", page=1, per_page=48)
                for a in r.json().get("items", []):
                    trovati[str(a["id"])] = a
        except Bloccato as e:
            return trovati, str(e)
    return trovati, None


def messaggio(annuncio):
    righe = ["💻 " + annuncio["title"], f"💶 {leggi_prezzo(annuncio):.2f} €"]
    totale = leggi_prezzo(annuncio, "total_item_price")
    if totale:
        righe[1] += f" ({totale:.2f} € con protezione acquisti)"
    if annuncio.get("status"):
        righe.append("📦 " + str(annuncio["status"]))
    link = annuncio.get("url") or f"/items/{annuncio['id']}"
    righe.append(link if link.startswith("http") else SITO + link)
    return "\n".join(righe)


def main():
    if not TOKEN or not CHAT_ID:
        sys.exit("Mancano TELEGRAM_TOKEN o TELEGRAM_CHAT_ID")
    stato = carica_stato()
    if time.time() < stato["pausa_fino"]:
        print("In pausa dopo un blocco di Vinted")
        return

    try:
        annunci, blocco = cerca_annunci()
    except (requests.RequestException, ValueError) as e:
        sys.exit(f"Errore nel leggere Vinted: {type(e).__name__}")

    if blocco:
        stato["blocchi"] += 1
        ore = min(2 ** (stato["blocchi"] - 1), 24)
        stato["pausa_fino"] = time.time() + ore * 3600
        print(f"Vinted ha rifiutato la richiesta ({blocco}). Pausa di {ore} ore")
        if stato["blocchi"] == 1:
            telegram(f"⚠️ Vinted ha bloccato il controllo ({blocco}). Riprovo piu' tardi.")
    else:
        stato["blocchi"] = 0

    visti = set(stato["visti"])
    nuovi = [a for i, a in annunci.items() if i not in visti]
    inviati = 0
    if not stato["avviato"]:
        # Primo avvio: memorizza gli annunci gia' online senza inviarli tutti
        if not blocco and telegram("✅ Bot attivo! Ti avviso dei nuovi computer "
                                   f"fino a {PREZZO_MAX} €."):
            stato["avviato"] = True
            stato["visti"] += [str(a["id"]) for a in nuovi]
    else:
        for a in sorted(nuovi, key=lambda a: int(a["id"])):
            prezzo = leggi_prezzo(a)
            buono = (prezzo is not None and PREZZO_MIN <= prezzo <= PREZZO_MAX
                     and titolo_valido(a.get("title", "")))
            if buono:
                if not telegram(messaggio(a)):
                    continue  # non segnato come visto: riprova al prossimo giro
                inviati += 1
                time.sleep(1)
            stato["visti"].append(str(a["id"]))

    salva_stato(stato)
    print(f"Annunci letti: {len(annunci)}, nuovi: {len(nuovi)}, inviati: {inviati}")


if __name__ == "__main__":
    main()
