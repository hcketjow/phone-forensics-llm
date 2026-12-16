import argparse
import os
import shutil
from aleapp import extract_and_import
from config import BIELIK_MODEL, OLLAMA_NUM_GPU, OLLAMA_URL, OLLAMA_WORKERS, RESULTS_DIR
from databases import find_database, new_run_directory
from agent_domains import DOMAINS
from agents import run_agents
from ocr import TextRecognizer
from collect_extracted_data import extract
from images import ImageAnalyzer, free_gpu
from transcription import Transcriber
from translation import Translator, translate_database
from unified import build_or_warn


def copy_database_to_results(database_path, results=RESULTS_DIR):
    source_directory = os.path.dirname(os.path.abspath(database_path))
    source_name = os.path.basename(source_directory).replace(" ", "_") or "extraction"
    run_directory, output_database = new_run_directory(results, f"{source_name}_processed")
    shutil.copy2(database_path, output_database)

    for media_directory in ("Photos", "Voices"):
        source_media_directory = os.path.join(source_directory, media_directory)
        if os.path.isdir(source_media_directory):
            shutil.copytree(
                source_media_directory,
                os.path.join(run_directory, media_directory),
            )
    return run_directory, output_database


def prepare_database(parser, args):
    if args.database and args.extraction:
        parser.error("Podaj albo --database, albo folder ekstrakcji, nie oba")
    if args.database:
        source_database = os.path.abspath(find_database(parser, args.database))
        try:
            run_directory, database_path = copy_database_to_results(source_database, args.results)
        except FileNotFoundError as error:
            parser.error(str(error))
        print(f"[1/4] Ekstrakcja pominięta. Kopia: {database_path}")
        print(f"Katalog: {run_directory}")
        return database_path
    extraction = args.extraction
    if not extraction:
        parser.error("Podaj folder ekstrakcji albo --database")
    if not os.path.isdir(extraction):
        parser.error(f"Folder ekstrakcji nie istnieje: {extraction}")
    print("[1/4] Ekstrakcja danych")
    run_directory, database_path = extract(extraction, args.results, args.no_media)
    print(f"Wynik: {database_path}")
    print(f"Katalog: {run_directory}")
    if not args.skip_aleapp:
        print("ALEAPP (bez sieci, ekstrakcja tylko do odczytu)")
        extract_and_import(extraction, run_directory, database_path)
    return database_path


def main():
    parser = argparse.ArgumentParser(description="Przetwarza ekstrakcję telefonu: ekstrakcja, zdjęcia, nagrania, tłumaczenie, wspólne tabele")
    parser.add_argument("extraction", nargs="?", default=None, help="folder ze systemem plików wybranej ekstrakcji")
    parser.add_argument("--database", help="istniejąca baza data.db; pomija etap ekstrakcji")
    parser.add_argument("--results", default=RESULTS_DIR, help="katalog, w którym zostanie utworzony wynikowy run")
    parser.add_argument("--no-media", action="store_true", help="nie eksportuj zdjęć i nagrań do katalogów Photos/Voices")
    parser.add_argument("--skip-images", action="store_true", help="pomija analizę obrazów")
    parser.add_argument("--skip-transcription", action="store_true", help="pomija Whisper")
    parser.add_argument("--skip-translation", action="store_true", help="pomija tłumaczenie Bielikiem przez Ollama")
    parser.add_argument("--skip-aleapp", action="store_true", help="pomija ALEAPP")
    parser.add_argument("--with-agents", action="store_true", help="uruchamia też agentów LLM przeszukujących tabele aplikacji (długo, domyślnie wyłączone)")
    parser.add_argument("--agents", default=",".join(DOMAINS), help="agenci LLM do uruchomienia, oddzieleni przecinkami")
    parser.add_argument("--no-memory", action="store_true", help="agenci oceniają wszystko od nowa, bez pamięci decyzji z wcześniejszych telefonów")
    parser.add_argument("--num-gpu", default=str(OLLAMA_NUM_GPU), help="warstwy modelu Ollamy na GPU (domyślnie %(default)s = wszystkie; 'auto' = Ollama decyduje) – dla tłumaczenia i agentów")
    parser.add_argument("--workers", type=int, default=OLLAMA_WORKERS, help="równoległe zapytania agentów (pełny zysk przy OLLAMA_NUM_PARALLEL >= workers)")
    parser.add_argument("--model", default=BIELIK_MODEL, help="model LLM w Ollama")
    parser.add_argument("--ollama", default=OLLAMA_URL, help="adres API lokalnej Ollamy")
    args = parser.parse_args()
    database_path = prepare_database(parser, args)

    if not args.skip_images:
        print("[2/4] Analiza obrazów")
        ImageAnalyzer(database_path).run()
        free_gpu()
        print("Rozpoznawanie tekstu na obrazach (OCR)")
        TextRecognizer(database_path).run()
    if not args.skip_transcription:
        print("[3/4] Transkrypcja nagrań Whisper")
        Transcriber(database_path).run()
    free_gpu()
    num_gpu = None if args.num_gpu.lower() == "auto" else int(args.num_gpu)

    if not args.skip_translation:
        print("[4/4] Tłumaczenie Bielikiem")
        translate_database(Translator(args.model, args.ollama, num_gpu=num_gpu), database_path)
    if args.with_agents:
        print("Agenci LLM (wyszukiwanie danych i odrzucanie szumu)")
        run_agents(database_path, [name.strip() for name in args.agents.split(",") if name.strip()],
                   args.model, args.ollama, num_gpu=num_gpu, workers=args.workers, use_memory=not args.no_memory)
    print("Wspólne tabele danych (adaptery, dekodery, agenci, media)")
    build_or_warn(database_path)
    print(f"Zakończono. Wynik SQLite: {database_path}")


if __name__ == "__main__":
    main()
