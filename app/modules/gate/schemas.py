from pydantic import AwareDatetime, BaseModel, Field


class MachinePunch(BaseModel):
    number: int = Field(ge=1, lt=2**31)
    at: AwareDatetime


class MachineBatch(BaseModel):
    punches: list[MachinePunch] = Field(max_length=200)


class MachineResults(BaseModel):
    results: list[str]


class Greeting(BaseModel):
    name: str
    kind: str  # IN, OUT or SAME
    time: str  # HH:MM in India
