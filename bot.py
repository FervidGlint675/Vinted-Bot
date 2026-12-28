"""Avvisa su Telegram quando su eBay Italia esce un portatile economico."""
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

# --- Impostazioni che puoi cambiare ---
PREZZO_MIN = 10
PREZZO_MAX = 120              # prezzo dell'oggetto, spedizione esclusa
RAM_MIN = 8                   # GB
SSD_MIN = 500                 # GB
FEEDBACK_MIN_PERCENTO = 97    # percentuale minima di feedback positivi
FEEDBACK_MIN_NUMERO = 10      # numero minimo di feedback del venditore

# --- Segreti: arrivano dalle variabili d'ambiente, mai dal codice ---
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
EBAY_APP_ID = os.environ.get("EBAY_APP_ID", "").strip()
EBAY_CERT_ID = os.environ.get("EBAY_CERT_ID", "").strip()

EBAY = "https://api.ebay.com"
CATEGORIA = "175672"          # Notebook, laptop e portatili
RICERCA = "(notebook, laptop, portatile, macbook, netbook, chromebook)"
PER_RICAMBI = "7000"          # condizione eBay "per parti di ricambio / non funzionante"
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
    r"|non testat\w+|da revisionare|difetto|bios lock\w*|password bios|as is|spares"
    r"|senza (hard disk|hdd|ssd|ram|schermo|batteria))\b")
SCARTA = re.compile(
    r"\b(sol[oa] (la |il |lo )?(scatol\w+|custodia|caricat\w+|box)|scatola vuota|empty box"
    r"|(laptop|notebook|macbook) (bag|case|sleeve|stand|cover|charger|backpack)"
    r"|per (il |lo )?(pc|laptop|notebook|macbook|computer|portatile)"
    r"|porta ?(pc|laptop|notebook|computer|macbook)"
    r"|giocattolo|bambin[oi]|clementoni|vtech|lisciani|quaderno|taccuino|moleskine|agenda)\b")
ACCESSORIO = re.compile(
    r"\b(borsa|borsetta|scheda madre|motherboard|cerniere?|coperchio|telaio|palmrest|ssd|memoria|custodia|cover|zaino|valigetta|caricat\w+|caricabatter\w+|alimentatore"
    r"|batteria|tastiera|mouse|supporto|base|scatola|box|case|sleeve|schermo|display|ram"
    r"|hard disk|cavo|adattatore|dock\w*|stand|adesiv\w+|sticker\w*|gioco|giochi|cd|dvd"
    r"|libro|webcam|cuffie|monitor|ventola|charger|housse|pochette|tracolla)\b")


# --- Segnali di rischio cercati nella descrizione ---
FUORI_EBAY = re.compile(
    r"whats ?app|telegram|postepay|western union|ricarica|bonifico|amici e familiari"
    r"|friends and family|(contatt\w+|scriv\w+)[^.]{0,30}(prima di (acquistare|comprare)|email|mail)"
    r"|fuori (da )?ebay|gift ?card|criptovalut\w+|bitcoin")
GUASTO_TESTO = re.compile(
    r"non si accende|non funziona(nte)?\b|(per|come) (pezzi|ricamb\w+|parti)|da riparare"
    r"|non testat\w+|schermo (rotto|crepato)|bios (bloccato|lock\w*)|password (del )?bios"
    r"|visto e piaciuto|for parts|not working|as is\b")
RECENTE = re.compile(
    r"\bi[3579][- ]?(8|9|1[0-4])\d{2,3}[a-z]|\bultra [579]\b|\b(rtx|m[1-5])\b"
    r"|\bryzen\b|macbook.*20(1[89]|2\d)|\b(8|9|1[0-4])(a|ª|th) ?gen")
UE = set("AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())


class ErroreEbay(Exception):
    """eBay ha rifiutato la richiesta."""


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


def numero(valore):
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def prezzo_di(annuncio):
    return numero((annuncio.get("price") or {}).get("value"))


def misure(testo):
    """Tutte le quantita' in GB scritte nel testo."""
    testo = re.sub(r"(fino a|max\.?|massimo|espandibile a) \d+ ?(gb|tb)", " ", testo)
    return [int(n) * (1000 if u == "tb" else 1)
            for n, u in re.findall(r"\b(\d+) ?(gb|giga|tb)\b", testo)]


def trova_ram(testo, solo_vicino=False):
    """GB di RAM, oppure None se non e' chiaro."""
    for schema in (r"\b(\d+) ?(?:gb|giga) (?:di )?(?:memoria )?(?:ram|ddr)",
                   r"\bram:? (?:da |di )?(\d+) ?(?:gb|giga)"):
        for n in re.findall(schema, testo):
            if int(n) <= 64:
                return int(n)
    if solo_vicino:
        return None
    piccole = [m for m in misure(testo) if m <= 24]
    return max(piccole) if piccole else None


def trova_ssd(testo, solo_vicino=False):
    """(GB, tipo): tipo e' 'ssd', 'hdd' oppure '' se non specificato."""
    ha_ssd = re.search(r"\b(ssd|nvme|m\.2)\b", testo)
    ha_hdd = re.search(r"\b(hdd|hard disk|hd)\b", testo)
    vicino = []
    for schema in (r"\b(\d+) ?(gb|giga|tb) (?:di |m\.2 |nvme )?(?:ssd|nvme)\b",
                   r"\b(?:ssd|nvme):? (?:nvme |m\.2 )?(?:da |di )?(\d+) ?(gb|giga|tb)\b"):
        for n, u in re.findall(schema, testo):
            gb = int(n) * (1000 if u == "tb" else 1)
            if gb > 24:
                vicino.append(gb)
        if vicino:
            return max(vicino), "ssd"
    if solo_vicino:
        return None, ""
    grandi = [m for m in misure(testo) if m >= 100]
    if ha_ssd and not ha_hdd:
        return (max(grandi) if grandi else None), "ssd"
    if ha_hdd and not ha_ssd:
        return (max(grandi) if grandi else None), "hdd"
    return (max(grandi) if grandi and not ha_hdd else None), ""


def pulisci(testo):
    testo = html.unescape(re.sub(r"<(style|script).*?</\1>|<[^>]+>", " ", testo or "",
                                 flags=re.S | re.I))
    return " ".join(testo.lower().split())


def caratteristiche(a, dettagli):
    """Cerca RAM e disco nel titolo, poi nella scheda, poi nella descrizione."""
    titolo = pulisci(a["title"])
    descrizione = pulisci(dettagli.get("description"))
    ram = trova_ram(titolo)
    disco, tipo = trova_ssd(titolo)
    for voce in dettagli.get("localizedAspects") or []:
        nome, valore = voce.get("name", "").lower(), str(voce.get("value", "")).lower()
        valori = misure(valore)
        if ram is None and valori and re.search(r"\bram\b", nome):
            ram = max(valori)
        if "ssd" in nome and valori and tipo != "ssd":
            disco, tipo = max(valori), "ssd"
        elif not tipo and re.search(r"tipo.*(disco|unit|memorizz|archiv)", nome):
            tipo = "ssd" if "ssd" in valore else "hdd" if "hdd" in valore else ""
        elif disco is None and valori and re.search(r"(disco|unit|archiviaz|memorizz)", nome):
            disco = max(valori)
    if ram is None:
        ram = trova_ram(descrizione, solo_vicino=True)
    if disco is None:
        trovato, tipo_trovato = trova_ssd(descrizione, solo_vicino=True)
        if trovato:
            disco, tipo = trovato, tipo_trovato
    return ram, disco, tipo


def caratteristiche_ok(ram, disco, tipo):
    """Scarta solo cio' che e' sicuramente sotto il minimo."""
    if ram is not None and ram < RAM_MIN:
        return False
    if disco is not None and disco < SSD_MIN:
        return False
    return tipo != "hdd"


def segnali_rischio(a, dettagli):
    """Elenco dei motivi per stare attenti: non e' una prova di truffa."""
    segnali = []
    testo = pulisci(a["title"]) + " " + pulisci(dettagli.get("description"))
    if not dettagli:
        segnali.append("non sono riuscito a leggere la descrizione")
    if FUORI_EBAY.search(testo):
        segnali.append("parla di contatti o pagamenti fuori da eBay")
    if GUASTO_TESTO.search(testo):
        segnali.append("la descrizione accenna a guasti o a oggetti non testati")
    if prezzo_di(a) < 80 and RECENTE.search(pulisci(a["title"])):
        segnali.append("prezzo molto basso per un modello recente")
    if (numero(a["seller"].get("feedbackScore")) or 0) < 50:
        segnali.append("venditore con pochi feedback")
    if (dettagli.get("returnTerms") or {}).get("returnsAccepted") is False:
        segnali.append("non accetta resi")
    paese = (a.get("itemLocation") or {}).get("country")
    if paese and paese not in UE:
        segnali.append(f"spedito da fuori UE ({paese}), possibile dogana")
    return segnali


def annuncio_valido(a):
    prezzo = prezzo_di(a)
    if prezzo is None or not PREZZO_MIN <= prezzo <= PREZZO_MAX:
        return False
    if str(a.get("conditionId")) == PER_RICAMBI:
        return False
    venditore = a.get("seller") or {}
    if (numero(venditore.get("feedbackPercentage")) or 0) < FEEDBACK_MIN_PERCENTO:
        return False
    if (numero(venditore.get("feedbackScore")) or 0) < FEEDBACK_MIN_NUMERO:
        return False
    return titolo_valido(a.get("title", ""))


def carica_stato():
    stato = json.loads(FILE_STATO.read_text()) if FILE_STATO.exists() else {}
    if stato.get("fonte") != "ebay":  # riparte da zero dopo il passaggio da Vinted
        stato = {"fonte": "ebay", "visti": [], "avviato": False, "errore": ""}
    return stato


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


def cerca_annunci():
    """Chiede a eBay i portatili appena messi in vendita."""
    r = requests.post(
        EBAY + "/identity/v1/oauth2/token", auth=(EBAY_APP_ID, EBAY_CERT_ID),
        data={"grant_type": "client_credentials",
              "scope": "https://api.ebay.com/oauth/api_scope"}, timeout=20)
    if r.status_code in (400, 401, 403):
        raise ErroreEbay(f"chiavi non accettate, codice {r.status_code}")
    r.raise_for_status()
    accesso = r.json()["access_token"]

    r = requests.get(
        EBAY + "/buy/browse/v1/item_summary/search",
        headers={"Authorization": "Bearer " + accesso,
                 "X-EBAY-C-MARKETPLACE-ID": "EBAY_IT"},
        params={"q": RICERCA, "category_ids": CATEGORIA, "sort": "newlyListed",
                "limit": 200,
                "filter": f"price:[{PREZZO_MIN}..{PREZZO_MAX}],priceCurrency:EUR,"
                          "buyingOptions:{FIXED_PRICE},deliveryCountry:IT"},
        timeout=30)
    if 400 <= r.status_code < 500:
        raise ErroreEbay(f"ricerca rifiutata, codice {r.status_code}")
    r.raise_for_status()
    return r.json().get("itemSummaries", []), accesso


def leggi_dettagli(annuncio, accesso):
    """Scheda completa dell'annuncio; vuota se eBay non la restituisce."""
    try:
        r = requests.get(
            EBAY + "/buy/browse/v1/item/" + quote(annuncio["itemId"], safe=""),
            headers={"Authorization": "Bearer " + accesso,
                     "X-EBAY-C-MARKETPLACE-ID": "EBAY_IT"}, timeout=20)
        return r.json() if r.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        return {}


def messaggio(a, ram, disco, tipo, segnali):
    prezzo = prezzo_di(a)
    righe = ["💻 " + a["title"], f"💶 {prezzo:.2f} €"]
    opzioni = a.get("shippingOptions") or [{}]
    spedizione = numero((opzioni[0].get("shippingCost") or {}).get("value"))
    if spedizione is None:
        righe[1] += " + spedizione da verificare"
    elif spedizione == 0:
        righe[1] += ", spedizione gratuita"
    else:
        righe[1] += f" + {spedizione:.2f} € spedizione = {prezzo + spedizione:.2f} €"
    testo_disco = "disco da verificare" if disco is None else f"{disco} GB"
    if tipo == "ssd":
        testo_disco = "SSD " + ("da verificare" if disco is None else testo_disco)
    elif disco is not None:
        testo_disco += " (controlla che sia SSD)"
    righe.append(f"🧠 RAM {f'{ram} GB' if ram else 'da verificare'} · 💾 {testo_disco}")
    if a.get("condition"):
        righe.append("📦 " + a["condition"])
    v = a["seller"]
    righe.append(f"⭐ Venditore: {v['feedbackPercentage']}% positivi "
                 f"({v['feedbackScore']} feedback)")
    if segnali:
        righe.append(("🔴" if len(segnali) > 1 or "fuori da eBay" in segnali[0] else "🟡") + " Attenzione:")
        righe += ["  • " + s for s in segnali]
    else:
        righe.append("🟢 Nessun segnale sospetto trovato")
    righe.append(a.get("itemWebUrl", ""))
    return "\n".join(righe)


def main():
    if not TOKEN or not CHAT_ID:
        sys.exit("Mancano TELEGRAM_TOKEN o TELEGRAM_CHAT_ID")
    if not EBAY_APP_ID or not EBAY_CERT_ID:
        print("In attesa delle chiavi eBay (EBAY_APP_ID e EBAY_CERT_ID)")
        return
    stato = carica_stato()

    try:
        annunci, accesso = cerca_annunci()
    except ErroreEbay as e:
        print("Errore eBay:", e)
        # Avvisa una volta sola per ogni tipo di errore
        if stato["errore"] != str(e) and telegram(f"⚠️ Errore eBay: {e}"):
            stato["errore"] = str(e)
            salva_stato(stato)
        return
    except (requests.RequestException, ValueError, KeyError) as e:
        sys.exit(f"eBay non raggiungibile: {type(e).__name__}")
    stato["errore"] = ""

    visti = set(stato["visti"])
    nuovi = [a for a in annunci if a["itemId"] not in visti]
    inviati = 0
    if not stato["avviato"]:
        # Primo avvio: memorizza gli annunci gia' online senza inviarli tutti
        if telegram(f"✅ Bot eBay attivo! Ho letto {len(annunci)} annunci. "
                    f"Ti avviso dei nuovi portatili fino a {PREZZO_MAX} €."):
            stato["avviato"] = True
            stato["visti"] += [a["itemId"] for a in reversed(nuovi)]
    else:
        for a in reversed(nuovi):  # dal piu' vecchio al piu' recente
            if annuncio_valido(a):
                dettagli = leggi_dettagli(a, accesso)
                ram, disco, tipo = caratteristiche(a, dettagli)
                if caratteristiche_ok(ram, disco, tipo):
                    testo = messaggio(a, ram, disco, tipo, segnali_rischio(a, dettagli))
                    if not telegram(testo):
                        continue  # non segnato come visto: riprova al prossimo giro
                    inviati += 1
                time.sleep(1)
            stato["visti"].append(a["itemId"])

    salva_stato(stato)
    print(f"Annunci letti: {len(annunci)}, nuovi: {len(nuovi)}, inviati: {inviati}")


if __name__ == "__main__":
    main()
