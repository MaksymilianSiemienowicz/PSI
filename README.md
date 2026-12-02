# Zwrotnik

Prototyp MVP aplikacji do pilnowania terminów zwrotów, rękojmi, gwarancji i ubezpieczeń zakupów. Interfejs jest po polsku i działa w przeglądarce.

## Uruchomienie

Wymagany jest Docker z Compose. Skopiuj `.env.example` do `.env`, ustaw własny `SECRET_KEY`, a następnie uruchom:

```sh
docker compose up --build -d
```

Aplikacja będzie dostępna pod adresem <http://localhost:8000>. Stan bazy MongoDB jest zachowywany w wolumenie `mongo_data`.

## MVP

- rejestracja i logowanie; hasła są przechowywane jako hashe, nigdy jako tekst jawny,
- konto użytkownika z możliwością zmiany hasła i zdjęcia profilowego,
- dodawanie, wyszukiwanie, edycja i usuwanie zakupów,
- terminy zwrotu (domyślnie 14 dni), rękojmi (domyślnie 24 miesiące), gwarancji i ubezpieczenia,
- pulpit z nadchodzącymi terminami i liczbą dni do ich końca,
- zdjęcia paragonów i profile zapisane w GridFS w MongoDB,
- CSRF w formularzach i izolacja danych każdego użytkownika.

Dokumenty zakupów są przechowywane w kolekcji MongoDB `purchases`, konta w `users`, a pliki zdjęć w kolekcjach GridFS `uploads.files` i `uploads.chunks`. Aplikacja nie zapisuje tych danych w lokalnym systemie plików kontenera. Powiadomienia w tym prototypie są widoczne na pulpicie; aplikacja nie wysyła e-maili ani powiadomień push.

## Przydatne polecenia

```sh
docker compose logs -f app
docker compose ps
docker compose down
```

`docker compose down` zachowuje dane. Aby usunąć również dane prototypu, użyj `docker compose down -v`.

Przed wystawieniem aplikacji poza własny komputer ustaw długi, losowy `SECRET_KEY`, dodaj uwierzytelnianie MongoDB i włącz HTTPS oraz bezpieczne ciasteczka sesyjne.
