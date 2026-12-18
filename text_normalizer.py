
import unicodedata


class TextNormalizer:
    """Normaliza textos para comparação sem alterar o conteúdo original."""

    @staticmethod
    def normalize(
        text: str,
        ignore_accents: bool = False,
    ) -> str:
        """
        Normaliza um texto para comparação.

        - Padroniza caracteres Unicode.
        - Ignora diferenças entre maiúsculas e minúsculas.
        - Remove espaços duplicados.
        - Permite ignorar acentos opcionalmente.
        - Preserva pontuação e números.
        """

        if not isinstance(text, str):
            raise TypeError("O valor informado deve ser uma string.")

        normalized = unicodedata.normalize("NFKC", text)

        normalized = normalized.casefold()

        normalized = " ".join(normalized.split())

        if ignore_accents:
            normalized = unicodedata.normalize(
                "NFD",
                normalized,
            )

            normalized = "".join(
                character
                for character in normalized
                if unicodedata.category(character) != "Mn"
            )

            normalized = unicodedata.normalize(
                "NFC",
                normalized,
            )

        return normalized

    @staticmethod
    def are_equal(
        first: str,
        second: str,
        ignore_accents: bool = False,
    ) -> bool:
        """Compara dois textos considerando as regras de normalização."""

        return (
            TextNormalizer.normalize(first, ignore_accents)
            ==
            TextNormalizer.normalize(second, ignore_accents)
        )
