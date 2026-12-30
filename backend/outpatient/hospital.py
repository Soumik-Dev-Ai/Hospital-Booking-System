"""Narrow, synthetic FHIR R4 fixtures. No general FHIR client or remote destinations."""
from datetime import date
from .fixtures import PEOPLE
from services.scheduling import utc


def mpi_lookup(identifier):
    ids = PEOPLE[:2] if identifier == "DUP" else (identifier,) if identifier in PEOPLE else ()
    return [{"resourceType": "Patient", "id": code, "active": True,
             "birthDate": "2020-03-01" if code == "P200" else "1990-02-03",
             "identifier": [{"system":"urn:demo:mpi", "value":code}]} for code in ids]


def verified(identifier, proxy):
    matches = mpi_lookup(identifier)
    if len(matches) != 1 or not matches[0]["active"]:
        return False
    person = matches[0]
    born, today = date.fromisoformat(person["birthDate"]), date.today()
    minor = today.year - born.year - ((today.month, today.day) < (born.month, born.day)) < 18
    if not proxy:
        return not minor
    # Demo delegation registry. The live equivalent needs independent proof of authority.
    links = {"G200": "P200", "C100": "P100"}
    return links.get(proxy) == person["id"]


def consent(identifier, allowed):
    return {"resourceType": "Consent", "status": "active" if allowed else "inactive",
            "patient": {"reference": "Patient/" + identifier},
            "scope": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/consentscope",
                                  "code": "patient-privacy"}]},
            "category": [{"text": "Synthetic appointment coordination"}],
            "provision": {"type": "permit" if allowed else "deny"}}


def appointment_resource(appointment, subject, state):
    """Only the encounter, time and pseudonymous references reach the in-process sink."""
    status = {"checked_in":"checked-in", "completed":"fulfilled", "no_show":"noshow",
              "cancelled":"cancelled", "booked":"booked"}[state]
    return {"resourceType":"Appointment", "id":str(appointment.id), "status":status,
            "start": utc(appointment.scheduled_at).isoformat(),
            "end": utc(appointment.ends_at).isoformat(),
            "serviceType": [{"text": "Outpatient review"}],
            "participant":[{"actor":{"reference":"Patient/"+subject}, "status":"accepted"},
                           {"actor":{"reference":"Practitioner/"+str(appointment.doctor_id)},
                            "status":"accepted"}]}
