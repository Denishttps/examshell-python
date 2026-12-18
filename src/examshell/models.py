import ast
import re

from pydantic import BaseModel, Field
from pydantic import field_validator

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


class Description(BaseModel):
    en: str
    de: str = ""
    fr: str = ""
    es: str = ""
    it: str = ""
    ru: str = ""
    tr: str = ""
    zh: str = ""
    ar: str = ""

    def languages(self) -> dict[str, str]:
        """Return only the languages that actually have a description."""
        return {lang: text for lang, text in self.model_dump().items() if text}


class Example(BaseModel):
    input: str
    output: str

    @field_validator("input")
    @classmethod
    def input_must_be_function_call(cls, value: str) -> str:
        try:
            expression = ast.parse(value, mode="eval").body
            if not isinstance(expression, ast.Call) or not isinstance(
                expression.func, ast.Name
            ):
                raise ValueError("must be a call to a named function")
            for argument in expression.args:
                ast.literal_eval(argument)
            for keyword in expression.keywords:
                if keyword.arg is None:
                    raise ValueError("cannot use unpacked keyword arguments")
                ast.literal_eval(keyword.value)
        except (SyntaxError, ValueError, TypeError) as exc:
            raise ValueError(
                "must be a function call with literal arguments"
            ) from exc
        return value

    @field_validator("output")
    @classmethod
    def output_must_be_literal(cls, value: str) -> str:
        try:
            ast.literal_eval(value)
        except (SyntaxError, ValueError, TypeError) as exc:
            raise ValueError("must be a Python literal") from exc
        return value

    @property
    def function_name(self) -> str:
        return ast.parse(self.input, mode="eval").body.func.id


class Task(BaseModel):
    id: int
    level: int
    difficulty: str
    name: str
    file: str
    description: Description
    signature: str
    examples: list[Example]
    forbidden: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def name_must_be_safe(cls, value: str) -> str:
        # The name becomes a directory name: never allow path traversal.
        if not _SAFE_NAME.match(value) or ".." in value:
            raise ValueError("must be a plain directory name")
        return value

    @field_validator("file")
    @classmethod
    def file_must_be_python_module(cls, value: str) -> str:
        stem = value.removesuffix(".py")
        if (
            not value.endswith(".py")
            or not stem.isidentifier()
        ):
            raise ValueError("must be a plain Python file name")
        return value

    @field_validator("forbidden", mode="before")
    @classmethod
    def forbidden_none_is_empty(cls, value):
        return [] if value is None else value

    @property
    def required_functions(self) -> list[str]:
        """Function names the examples call, in first-use order."""
        names: list[str] = []
        for example in self.examples:
            if example.function_name not in names:
                names.append(example.function_name)
        return names
