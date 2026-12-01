import argparse
import os
import shutil
import sqlite3
from datetime import datetime

from aleapp import extract_and_import
from adapters import EXTRACTION_DIR, OLLAMA_NUM_GPU, OLLAMA_WORKERS, RESULTS_DIR
from agent_domains import DOMAINS
from agents import run_agents
from ocr import run as recognize_text
from collect_extracted_data import extract
from images import free_gpu, run as analyze_images
from transcription import run as transcribe
from translation import TlumaczLLM, translate_table
from unified import build_or_warn


def existing_database(path):
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"nie znaleziono bazy SQLite: {path}")
    return os.path.abspath(path)


def copy_database_to_results(database_path, results=RESULTS_DIR):
    source_directory = os.path.dirname(os.path.abspath(database_path))
    source_name = os.path.basename(source_directory).replace(" ", "_") or "extraction"
    run_directory = os.path.join(results, f"{source_name}_processed_{datetime.now():%Y-%m-%d_%H%M%S}")
    os.makedirs(run_directory)
    output_database = os.path.join(run_directory, "data.db")
    shutil.copy2(database_path, output_database)

    for media_directory in ("Photos", "Voices"):
        source_media_directory = os.path.join(source_directory, media_directory)
        if os.path.isdir(source_media_directory):
            shutil.copytree(
                source_media_directory,
                os.path.join(run_directory, media_directory),
            )
    return run_directory, output_database


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("extraction", nargs="?", default=None,
                        help="folder ze systemem plików wybranej ekstrakcji")
    parser.add_argument("--database", help="istniejąca baza data.db; pomija etap ekstrakcji")
    parser.add_argument("--results", default=RESULTS_DIR,
                        help="katalog, w którym zostanie utworzony wynikowy run")
    parser.add_argument("--no-media", action="store_true",
                        help="nie eksportuj zdjęć i nagrań do katalogów Photos/Voices")
    parser.add_argument("--skip-images", action="store_true", help="pomija analizę obrazów")
    parser.add_argument("--skip-transcription", action="store_true", help="pomija Whisper")
    parser.add_argument("--skip-translation", action="store_true",
                        help="pomija tłumaczenie Bielikiem przez Ollama")
    parser.add_argument("--skip-aleapp", action="store_true", help="pomija ALEAPP")
    parser.add_argument("--with-agents", action="store_true",
                        help="uruchamia też agentów LLM przeszukujących tabele aplikacji (długo, domyślnie wyłączone)")
    parser.add_argument("--agents", default=",".join(DOMAINS),
                        help="agenci LLM do uruchomienia, oddzieleni przecinkami")
    parser.add_argument("--no-memory", action="store_true",
                        help="agenci oceniają wszystko od nowa, bez pamięci decyzji z wcześniejszych telefonów")
    parser.add_argument("--num-gpu", default=str(OLLAMA_NUM_GPU),
                        help="warstwy modelu Ollamy na GPU (domyślnie %(default)s = wszystkie; 'auto' = Ollama "
                             "decyduje) – dla tłumaczenia i agentów")
    parser.add_argument("--workers", type=int, default=OLLAMA_WORKERS,
                        help="równoległe zapytania agentów (pełny zysk przy OLLAMA_NUM_PARALLEL >= workers)")
    parser.add_argument("--model", default="SpeakLeash/bielik-11b-v3.0-instruct:Q4_K_M",
                        help="model LLM w Ollama")
    parser.add_argument("--ollama", default="http://127.0.0.1:11434",
                        help="adres API lokalnej Ollamy")
    args = parser.parse_args()

    if args.database and args.extraction:
        parser.error("podaj albo --database, albo folder ekstrakcji, nie oba")

    database_path = None
    if args.database:
        try:
            source_database = existing_database(args.database)
            run_directory, database_path = copy_database_to_results(source_database, args.results)
            print(f"[1/4] Ekstrakcja pominięta; kopia: {database_path}")
            print(f"  katalog: {run_directory}")
        except FileNotFoundError as error:
            parser.error(str(error))
    else:
        extraction = args.extraction or EXTRACTION_DIR
        if not os.path.isdir(extraction):
            parser.error(f"folder ekstrakcji nie istnieje: {extraction}")
        print("[1/4] Ekstrakcja danych")
        run_dir, database_path = extract(extraction, args.results, args.no_media)
        print(f"  wynik: {database_path}")
        print(f"  katalog: {run_dir}")
        if not args.skip_aleapp:
            print("ALEAPP (bez sieci, ekstrakcja tylko do odczytu)")
            extract_and_import(extraction, run_dir, database_path)

    if not args.skip_images:
        print("\n[2/4] Analiza obrazów")
        analyze_images(database_path)
        free_gpu()
        print("  Rozpoznawanie tekstu na obrazach (OCR)")
        recognize_text(database_path)

    if not args.skip_transcription:
        print("\n[3/4] Transkrypcja nagrań Whisper")
        transcribe(database_path)
    free_gpu()
    num_gpu = None if args.num_gpu.lower() == "auto" else int(args.num_gpu)

    if not args.skip_translation:
        print("\n[4/4] Tłumaczenie Bielikiem")
        translator = TlumaczLLM(args.model, args.ollama, num_gpu=num_gpu)
        connection = sqlite3.connect(database_path)
        for table, column in (
            ("messages", "body"),
            ("transcriptions", "text"),
            ("image_analysis", "description"),
        ):
            translate_table(connection, translator, table, column)
        connection.commit()
        connection.close()

    if args.with_agents:
        print("\nAgenci LLM (wyszukiwanie danych i odrzucanie szumu)")
        run_agents(database_path, [name.strip() for name in args.agents.split(",") if name.strip()],
                   args.model, args.ollama, num_gpu=num_gpu, workers=args.workers, use_memory=not args.no_memory)

    print("\nWspólne tabele danych (adaptery, dekodery, agenci, media)")
    build_or_warn(database_path)

    print(f"\nZakończono. Wynik SQLite: {database_path}")


if __name__ == "__main__":
    main()
