"""Модели параметров инструментов MCP (pydantic-схемы аргументов).

Модели объявлены в отдельном модуле: функции-инструменты импортируют их и
используют в аннотациях сигнатур (аннотации функций выполняются в момент
определения, поэтому модуль моделей не зависит от generators/ и editors/).
"""

from pydantic import BaseModel, Field


class Replacement(BaseModel):
    """Пара «найти/заменить» для правки текста (учёт регистровый, все вхождения)."""

    old: str = Field(description="Искомый текст (дословно, с учётом регистра)")
    new: str = Field(description="Замена")


class CellEdit(BaseModel):
    """Правка одной ячейки книги xlsx."""

    sheet: str = Field(default="", description="Имя листа; пусто — активный лист")
    cell: str = Field(description="Адрес ячейки, например A1")
    value: str = Field(
        description="Новое значение (числовые строки сохраняются числами; пустая строка — очистить ячейку)"
    )


class SheetRename(BaseModel):
    """Переименование листа книги xlsx."""

    old: str = Field(description="Текущее имя листа")
    new: str = Field(description="Новое имя (до 31 знака)")


class PdfMetadata(BaseModel):
    """Метаданные PDF-документа."""

    title: str = Field(default="", description="Заголовок документа")
    author: str = Field(default="", description="Автор")
    subject: str = Field(default="", description="Тема")
    keywords: str = Field(default="", description="Ключевые слова")


class XlsxSheet(BaseModel):
    """Один лист книги xlsx."""

    name: str = Field(description="Имя листа (до 31 знака)")
    headers: list[str] = Field(default_factory=list, description="Заголовки колонок — первая строка листа")
    rows: list[list[str]] = Field(
        default_factory=list, description="Строки данных; каждая строка — список ячеек (значениями-строками)"
    )


class PptxSlide(BaseModel):
    """Один слайд презентации pptx."""

    title: str = Field(description="Заголовок слайда")
    bullets: list[str] = Field(default_factory=list, description="Пункты тела слайда (маркированный список)")
    notes: str = Field(default="", description="Заметки к слайду (для докладчика)")
