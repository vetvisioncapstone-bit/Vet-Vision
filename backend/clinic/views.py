import re
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from django.db.models import Count, DateField, Exists, F, Max, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Cast, Greatest
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.models import User
from accounts.views import revoke_sessions
from core.ids import branch_letter, next_id
from core.pagination import paginate, wants_page
from core.validators import data_url
from core.permissions import IsAdmin, IsClinicStaff, IsCustomer, abilities, branch_by_town, require, scope_branch

from inventory.models import Inventory, Product, Service, ServiceBranchPrice, ServiceProductUsage
from sales.models import Sale, SaleDetail, ServiceDetail, ServiceTransaction
from sales.views import create_sale, undo_sale

from .models import Branch, Customer, MedicalRecord, Pet, Staff

FOLLOW_UP = "Follow-up needed"


def _age(dob):
    if not dob:
        return ""
    today = date.today()
    return max(0, today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day)))


def _split_name(customer):
    if customer.first_name or customer.last_name:
        return customer.first_name or "", customer.last_name or ""
    parts = (customer.customer_name or "").rsplit(" ", 1)
    return (parts[0], parts[1]) if len(parts) == 2 else (parts[0], "")


def consultation_row(r, light=False):
    """`light` leaves out the attached images (large base64 strings); the detail endpoint returns them."""
    return {
        "id": r.record_id,
        "date": r.record_date.isoformat(),
        "weight": r.weight or "",
        "notes": r.treatment or "",
        "services": r.services or "",
        "availedItems": r.availed_items or [],
        "totalPrice": float(r.total_price or 0),
        "remarks": r.remarks or "",
        "labResults": [] if light else (r.lab_results or []),
        "waivers": [] if light else (r.waivers or []),
        "followUp": r.follow_up,
        "followUpNote": r.follow_up_note or "",
        "followUpDate": r.follow_up_date.isoformat() if r.follow_up_date else "",
        "diagnosis": r.diagnosis or "",
        "prescription": r.prescription,
    }


def _last_visit(pet):
    """ISO date of the most recent visit (consultation or service transaction), or '' when there is none."""
    dates = [d for d in (getattr(pet, "last_record", None), getattr(pet, "last_service", None)) if d]
    return max(dates).isoformat() if dates else ""


def _purchases(pet):
    """Products bought at the counter for this pet (or by its owner, when the sale names no pet), for its history.
    Products handed out in a consultation are left out: that consultation already lists them."""
    in_visits = {i.get("saleId") for r in pet.records.all() for i in (r.availed_items or []) if isinstance(i, dict)}
    lines = (SaleDetail.objects.select_related("sale", "product")
             .filter(Q(pet=pet) | Q(pet__isnull=True, sale__customer_id=pet.customer_id))
             .exclude(sale_id__in=in_visits - {None}).order_by("sale__sale_date", "sale_id", "sale_detail_id"))
    out = {}
    for d in lines:
        s = out.setdefault(d.sale_id, {"id": d.sale_id, "date": d.sale.sale_date.isoformat(), "items": [], "total": 0.0})
        s["items"].append({"name": d.product.product_name, "quantity": d.quantity, "price": float(d.unit_price or 0)})
        s["total"] += float(d.line_total or 0)
    return list(out.values())


def patient_row(pet, light=False):
    c = pet.customer
    first, last = _split_name(c)
    created = pet.created_at.date() if pet.created_at else c.date_registered
    return {
        "id": pet.pet_id,
        "ownerId": c.customer_id,
        "ownerName": first,
        "ownerSurname": last,
        "ownerEmail": c.email or "",
        "ownerAddress": c.address or "",
        "ownerMobile": c.contact_no or "",
        "petName": pet.pet_name,
        "petSpecie": pet.species or "",
        "petBreed": pet.breed or "",
        "petSex": pet.sex or "",
        "petDob": pet.date_of_birth.isoformat() if pet.date_of_birth else "",
        "petAge": _age(pet.date_of_birth),
        "petMarking": pet.color_marking or "",
        "branch": c.branch.town,
        "status": pet.status,
        "followUpNote": pet.follow_up_note or "",
        "followUpDate": pet.follow_up_date.isoformat() if pet.follow_up_date else "",
        "createdAt": created.isoformat() if created else "",
        "lastVisit": _last_visit(pet),
        "consultations": [consultation_row(r, light) for r in pet.records.all()],
        "purchases": [] if light else _purchases(pet),  # only the single-patient view needs them
    }


def _year_param(request, name):
    raw = request.query_params.get(name)
    if not raw:
        return None
    if not raw.isdigit() or not 1900 <= int(raw) <= 2200:
        raise serializers.ValidationError({name: "Enter a four-digit year."})
    return int(raw)


def _registered_in(year):
    """Pets first registered in `year`. Older rows have no created_at, so fall back to the owner's join date."""
    return Q(created_at__year=year) | Q(created_at__isnull=True, customer__date_registered__year=year)


def _visited_in(year):
    """Pets with a consultation or a legacy service visit in `year`."""
    return Q(Exists(MedicalRecord.objects.filter(pet=OuterRef("pk"), record_date__year=year))) | Q(
        Exists(ServiceTransaction.objects.filter(pet=OuterRef("pk"), txn_date__year=year))
    )


def _pets(request, light=False):
    records = MedicalRecord.objects.order_by("record_date", "record_id")
    if light:
        records = records.defer("lab_results", "waivers")
    qs = (
        Pet.objects.select_related("customer__branch")
        .prefetch_related(Prefetch("records", queryset=records))
        # Most recent visit of any kind: a consultation record or a service transaction. Two separate subqueries:
        # aggregating both relations in one join multiplies their rows against each other and is very slow.
        .annotate(
            last_record=Subquery(
                MedicalRecord.objects.filter(pet=OuterRef("pk")).order_by("-record_date").values("record_date")[:1]
            ),
            last_service=Subquery(
                ServiceTransaction.objects.filter(pet=OuterRef("pk")).order_by("-txn_date").values("txn_date")[:1]
            ),
        )
    )
    qs = scope_branch(qs, request.user, field="customer__branch_id", requested_town=request.query_params.get("branch"))
    statuses = [x for x in request.query_params.get("status", "").split(",") if x]
    if statuses:
        qs = qs.filter(status__in=statuses)
    # Every word must match the pet name or something about the owner ("juan santos" finds Juan Santos).
    for term in request.query_params.get("q", "").split():
        qs = qs.filter(
            Q(pet_name__icontains=term) | Q(customer__customer_name__icontains=term)
            | Q(customer__first_name__icontains=term) | Q(customer__last_name__icontains=term)
            | Q(customer__email__icontains=term) | Q(customer__contact_no__icontains=term)
        )
    year = _year_param(request, "year")
    if year:
        qs = qs.filter(_registered_in(year))
    visit_year = _year_param(request, "visitYear")
    if visit_year:
        qs = qs.filter(_visited_in(visit_year))
    # Most recent activity first: the latest visit, or the registration date for a pet not seen yet (PostgreSQL's
    # GREATEST skips NULLs). Sorting by registration alone put a page of new, never-seen pets on top.
    activity = Greatest("last_record", "last_service", Cast("created_at", DateField()))
    return qs.order_by(activity.desc(nulls_last=True), F("created_at").desc(nulls_last=True), "-pet_id")


def _patient_stats(request):
    """Headline counts for the branch the caller can see. They ignore the search and status filters on purpose,
    so the cards do not change while typing in the search box."""
    base = scope_branch(
        Pet.objects.all(), request.user, field="customer__branch_id", requested_town=request.query_params.get("branch")
    )
    # "This month" means the month of the most recent recorded visit, so the card still means something when the
    # history ends before today (as the imported clinic data does). Once visits are being recorded, it is the
    # current month.
    anchor = MedicalRecord.objects.aggregate(d=Max("record_date"))["d"] or date.today()
    visited_this_month = MedicalRecord.objects.filter(
        pet=OuterRef("pk"), record_date__year=anchor.year, record_date__month=anchor.month
    )
    # Years the "Registered in" / "Visited in" pickers offer. Registration years are cheap to collect and, for this
    # clinic's data, span the same range as the visit history.
    years = {d.year for d in base.dates("created_at", "year")}
    years |= {d.year for d in base.filter(created_at__isnull=True).dates("customer__date_registered", "year")}
    return {
        "years": sorted(years, reverse=True),
        "total": base.count(),
        "followUpNeeded": base.filter(status=FOLLOW_UP).count(),
        "activeThisMonth": base.filter(status="Active").filter(Exists(visited_this_month)).count(),
    }


class PatientInput(serializers.Serializer):
    ownerName = serializers.CharField(max_length=60)
    ownerSurname = serializers.CharField(max_length=60)
    ownerEmail = serializers.EmailField(max_length=100, required=False, allow_blank=True)  # many owners have none
    ownerAddress = serializers.CharField(max_length=120)
    ownerMobile = serializers.CharField(max_length=20)
    petName = serializers.CharField(max_length=40)
    petSpecie = serializers.CharField(max_length=15)
    petBreed = serializers.CharField(max_length=40)
    petSex = serializers.CharField(max_length=10)
    petDob = serializers.DateField(required=False, allow_null=True)  # many owners do not know it
    petAge = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    petMarking = serializers.CharField(max_length=40, required=False, allow_blank=True)
    branch = serializers.CharField(required=False)


def _apply_owner(customer, d):
    customer.first_name = d["ownerName"].strip()
    customer.last_name = d["ownerSurname"].strip()
    customer.customer_name = f"{customer.first_name} {customer.last_name}".strip()[:80]
    customer.email = d.get("ownerEmail", "").strip().lower() or None  # NULL, not "": the column is unique
    customer.address = d["ownerAddress"].strip()
    customer.contact_no = d["ownerMobile"].strip()


def _apply_pet(pet, d):
    pet.pet_name = d["petName"].strip()
    pet.species = d["petSpecie"]
    pet.breed = d["petBreed"].strip()
    pet.sex = d["petSex"]
    pet.date_of_birth = d.get("petDob")
    pet.color_marking = (d.get("petMarking") or "").strip() or None


EMAIL_TAKEN = {"ownerEmail": "That owner email is already registered to another owner."}


class PatientList(APIView):
    permission_classes = [IsClinicStaff]

    def get(self, request):
        if wants_page(request):
            return paginate(request, _pets(request, light=True), lambda p: patient_row(p, light=True),
                            extra={"stats": _patient_stats(request)})
        return Response([patient_row(p) for p in _pets(request)])

    @transaction.atomic
    def post(self, request):
        require(request.user, "patients.edit", "Your position cannot register patients.")
        s = PatientInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        user = request.user
        branch = user.staff.branch if user.role == "staff" else branch_by_town(d.get("branch") or "")
        email = d.get("ownerEmail", "").strip().lower()
        if email and Customer.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError(EMAIL_TAKEN)
        letter = branch_letter(branch.branch_id)
        customer = Customer(
            customer_id=next_id(Customer, "customer_id", f"CUS-{letter}", 4),
            branch=branch,
            date_registered=date.today(),
        )
        _apply_owner(customer, d)
        customer.save()
        pet = Pet(pet_id=next_id(Pet, "pet_id", f"PET-{letter}", 5), customer=customer, status="Active")
        _apply_pet(pet, d)
        pet.save()
        return Response(patient_row(_pets(request).get(pk=pet.pk)), status=status.HTTP_201_CREATED)


class PatientDetail(APIView):
    permission_classes = [IsClinicStaff]

    def _get(self, request, pk):
        pet = _pets(request).filter(pk=pk).first()
        if pet is None:
            raise NotFound()
        return pet

    def get(self, request, pk):
        return Response(patient_row(self._get(request, pk)))

    @transaction.atomic
    def put(self, request, pk):
        require(request.user, "patients.edit", "Your position cannot edit patient details.")
        pet = self._get(request, pk)
        s = PatientInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        customer = pet.customer
        email = d.get("ownerEmail", "").strip().lower()
        if email and Customer.objects.filter(email__iexact=email).exclude(pk=customer.pk).exists():
            raise serializers.ValidationError(EMAIL_TAKEN)
        _apply_owner(customer, d)
        if request.user.role == "admin" and d.get("branch"):
            customer.branch = branch_by_town(d["branch"])
        customer.save()
        _apply_pet(pet, d)
        pet.save()
        return Response(patient_row(_pets(request).get(pk=pet.pk)))

    patch = put

    def delete(self, request, pk):
        if request.user.role != "admin":
            raise PermissionDenied("Staff must submit a delete request for admin approval.")
        pet = self._get(request, pk)
        record(request, "patient.delete", target=pet.pet_id)
        pet.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AvailedItem(serializers.Serializer):
    """One thing billed on a visit: a service from the clinic's catalog or a product from the branch's stock."""

    type = serializers.ChoiceField(choices=["Service", "Product"])
    serviceId = serializers.CharField(required=False, max_length=10)
    inventoryId = serializers.CharField(required=False, max_length=12)
    quantity = serializers.IntegerField(min_value=1, max_value=999, default=1)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)

    def validate(self, attrs):
        key = "serviceId" if attrs["type"] == "Service" else "inventoryId"
        if not attrs.get(key):
            raise serializers.ValidationError({key: "Pick the item from the list."})
        return attrs


MAX_ATTACHMENTS = 10  # per list, per visit


class Attachment(serializers.Serializer):
    name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    image = serializers.CharField(validators=[data_url])


class PrescriptionInput(serializers.Serializer):
    diagnosis = serializers.CharField(required=False, allow_blank=True, max_length=200)
    rx = serializers.CharField(max_length=4000)
    nextAppointment = serializers.DateField(required=False, allow_null=True)
    veterinarian = serializers.CharField(required=False, allow_blank=True, max_length=80)
    licenseNo = serializers.CharField(required=False, allow_blank=True, max_length=40)
    ptr = serializers.CharField(required=False, allow_blank=True, max_length=40)


HEALTHY = "Healthy (routine visit)"  # the diagnosis for a visit with no illness; the illness forecast skips it


class ConsultationInput(serializers.Serializer):
    date = serializers.DateField()
    weight = serializers.CharField(required=False, allow_blank=True, max_length=40)
    notes = serializers.CharField(allow_blank=False)
    availedItems = AvailedItem(many=True, required=False)
    remarks = serializers.CharField(required=False, allow_blank=True)
    labResults = Attachment(many=True, required=False, max_length=MAX_ATTACHMENTS)
    waivers = Attachment(many=True, required=False, max_length=MAX_ATTACHMENTS)
    followUp = serializers.BooleanField(required=False, default=False)
    diagnosis = serializers.CharField(required=False, allow_blank=True, max_length=200)  # or the reason for the visit
    followUpNote = serializers.CharField(required=False, allow_blank=True, max_length=200)  # the service that is due
    followUpDate = serializers.DateField(required=False, allow_null=True)
    prescription = PrescriptionInput(required=False, allow_null=True)


def _attachments(items):
    return [{"name": (x.get("name") or "").strip(), "image": x["image"]} for x in items or []]


def _kg(text):
    """'3.5 kg' -> Decimal('3.5'); None when there is no number."""
    m = re.search(r"\d+(?:\.\d+)?", text or "")
    return Decimal(m.group()) if m else None


# Services billed once per visit; the rest (injections, confinement days) take a quantity. Same list as the picker.
SINGLE_QUANTITY = {"SURGERY", "PROFESSIONAL FEE", "TEST KITS", "CBC/BLOOD CHEM", "GROOMING", "VACCINES"}


def weight_band(name):
    """(above, up_to) kg from a service name: "UPTO 5KG" -> (None, 5), "6 TO 10KG" -> (5, 10), "5KG ABOVE" ->
    (5, None); None when the name carries no range. A pet fits when above < weight <= up_to."""
    n = (name or "").upper()
    if m := re.search(r"UPTO\s*(\d+(?:\.\d+)?)\s*KG", n):
        return None, Decimal(m.group(1))
    if m := re.search(r"(\d+(?:\.\d+)?)\s*TO\s*(\d+(?:\.\d+)?)\s*KG", n):
        return Decimal(m.group(1)) - 1, Decimal(m.group(2))
    if m := re.search(r"(\d+(?:\.\d+)?)\s*KG\s*ABOVE", n):
        return Decimal(m.group(1)), None
    return None


def _bill_services(request, pet, branch, items, on, weight):
    """The visit's services become a service transaction, exactly like the clinic's own records, so they count
    in revenue, service demand, forecasts and reports. Prices are as entered (fees vary per case); the cost comes
    from the catalog. The service trigger deducts any supplies listed in service_product_usage."""
    catalog = {s.service_id: s for s in Service.objects.filter(pk__in=[i["serviceId"] for i in items], is_active=True)}
    missing = sorted({i["serviceId"] for i in items} - set(catalog))
    if missing:
        raise serializers.ValidationError({"availedItems": f"Unknown service: {', '.join(missing)}."})
    pet_kg = _kg(weight)
    for i in items:
        svc = catalog[i["serviceId"]]
        if svc.category in SINGLE_QUANTITY and i["quantity"] != 1:
            raise serializers.ValidationError({"availedItems": f"{svc.service_name} is billed once per visit."})
        band = weight_band(svc.service_name)
        if band and pet_kg is not None and ((band[1] is not None and pet_kg > band[1])
                                            or (band[0] is not None and pet_kg <= band[0])):
            raise serializers.ValidationError(
                {"availedItems": f"{svc.service_name} does not fit a {pet_kg:g} kg pet. Pick the service for its weight."})
    costs = {p.service_id: p.unit_capital
             for p in ServiceBranchPrice.objects.filter(service_id__in=list(catalog), branch=branch)}
    staff = request.user.staff if request.user.staff_id else None
    txn = ServiceTransaction.objects.create(
        service_txn_id=next_id(ServiceTransaction, "service_txn_id", f"SV-{branch_letter(branch.branch_id)}-", 6),
        branch=branch, customer=pet.customer, pet=pet, txn_date=on,
        txn_time=timezone.localtime().time().replace(microsecond=0), weight_kg=_kg(weight),
        payment_method="Cash", payment_status="Paid", total_amount=Decimal(0), created_by=staff,
    )
    total = Decimal(0)
    for i in items:
        capital = costs.get(i["serviceId"]) or Decimal(0)
        line_total, line_capital = i["price"] * i["quantity"], capital * i["quantity"]
        total += line_total
        ServiceDetail.objects.create(
            service_detail_id=next_id(ServiceDetail, "service_detail_id", "VD-", 7), service_txn=txn,
            service=catalog[i["serviceId"]], staff=staff, quantity=i["quantity"], unit_price=i["price"],
            unit_capital=capital, line_total=line_total, line_capital=line_capital,
            line_profit=line_total - line_capital,
        )
    txn.total_amount = total
    txn.save(update_fields=["total_amount"])
    record(request, "visit.create", target=txn.service_txn_id)
    return txn, catalog


class ConsultationCreate(APIView):
    """Save a visit. Besides the medical record, the billed services become a service transaction and the products
    handed out become a sale to the owner (stock is deducted by the database triggers), so the visit shows up on the
    dashboard, in forecasts and reports, and once in the owner's history."""

    permission_classes = [IsClinicStaff]

    @transaction.atomic
    def post(self, request, pk):
        require(request.user, "consult", "Your position cannot log consultations.")
        pet = _pets(request).filter(pk=pk).first()
        if pet is None:
            raise NotFound()
        s = ConsultationInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if d.get("prescription") or d.get("labResults"):
            require(request.user, "clinical", "Only a veterinarian can add prescriptions or laboratory results.")
        if any(i["type"] == "Product" for i in d.get("availedItems", [])):
            require(request.user, "sales", "Your position can bill services only, not products.")
        follow_up = d.get("followUp", False)
        note = (d.get("followUpNote") or "").strip() if follow_up else ""
        rx = d.get("prescription")
        # Every visit records its diagnosis (or "Healthy (routine visit)"): the illness forecast is built from them.
        diagnosis = (d.get("diagnosis") or (rx or {}).get("diagnosis") or "").strip()
        if not diagnosis:
            raise serializers.ValidationError({"diagnosis": "Enter the diagnosis, or the reason for the visit."})
        due = d.get("followUpDate") if follow_up else None
        if follow_up and not note:
            raise serializers.ValidationError({"followUpNote": "Choose the service the follow-up is for."})
        if follow_up and not due:
            raise serializers.ValidationError({"followUpDate": "Choose the date of the follow-up visit."})
        if due and due <= d["date"]:
            raise serializers.ValidationError({"followUpDate": "The follow-up must be after this visit."})

        branch = pet.customer.branch
        items = d.get("availedItems", [])
        services = [i for i in items if i["type"] == "Service"]
        products = [i for i in items if i["type"] == "Product"]
        txn, catalog = (None, {})
        if services:
            txn, catalog = _bill_services(request, pet, branch, services, d["date"], d.get("weight"))
        sale = create_sale(request, branch, products, customer=pet.customer, on=d["date"], pet=pet) if products else None
        names = {inv.inventory_id: inv.product.product_name for inv in
                 Inventory.objects.select_related("product").filter(pk__in=[i["inventoryId"] for i in products])}

        availed = []
        for i in items:
            service = i["type"] == "Service"
            entry = {
                "type": i["type"],
                "id": i["serviceId"] if service else i["inventoryId"],
                "name": catalog[i["serviceId"]].service_name if service else names[i["inventoryId"]],
                "quantity": i["quantity"],
                "price": float(i["price"]),
            }
            if not service:
                entry["saleId"] = sale.sale_id
            availed.append(entry)

        MedicalRecord.objects.create(
            record_id=next_id(MedicalRecord, "record_id", "MR-", 8),
            pet=pet,
            branch=branch,
            staff=request.user.staff if request.user.staff_id else None,
            record_date=d["date"],
            record_type="Consultation",
            treatment=d["notes"].strip(),
            remarks=(d.get("remarks") or "").strip() or None,
            weight=(d.get("weight") or "").strip() or None,
            services=", ".join(f"{a['name']} x{a['quantity']}" for a in availed) or None,
            availed_items=availed,
            total_price=sum((Decimal(str(a["price"])) * a["quantity"] for a in availed), Decimal(0)),
            lab_results=_attachments(d.get("labResults")),
            waivers=_attachments(d.get("waivers")),
            follow_up=follow_up,
            follow_up_note=note or None,
            follow_up_date=due,
            diagnosis=diagnosis,
            prescription=rx and {
                "rx": rx["rx"].strip(),
                "nextAppointment": rx["nextAppointment"].isoformat() if rx.get("nextAppointment") else "",
                **{k: (rx.get(k) or "").strip() for k in ("veterinarian", "licenseNo", "ptr")},
            },
            source_txn_id=txn.service_txn_id if txn else None,  # the owner's history then lists the visit once
        )
        if follow_up:
            pet.status, pet.follow_up_note, pet.follow_up_date = FOLLOW_UP, note, due
        elif pet.status == FOLLOW_UP and any(a["type"] == "Service" and a["name"] == pet.follow_up_note for a in availed):
            # Resolved only when the very service that was due got availed on this visit.
            pet.status, pet.follow_up_note, pet.follow_up_date = "Active", None, None
        pet.save(update_fields=["status", "follow_up_note", "follow_up_date"])
        return Response(patient_row(_pets(request).get(pk=pet.pk)), status=status.HTTP_201_CREATED)


def follow_up_row(pet):
    c = pet.customer
    first, last = _split_name(c)
    return {
        "id": pet.pet_id, "petName": pet.pet_name, "petSpecie": pet.species or "",
        "ownerName": f"{first} {last}".strip(), "ownerMobile": c.contact_no or "", "branch": c.branch.town,
        "service": pet.follow_up_note or "", "date": pet.follow_up_date.isoformat() if pet.follow_up_date else "",
    }


class FollowUpList(APIView):
    """Patients waiting for a follow-up visit, soonest first; follow-ups set before dates were asked for come last.
    The Follow-ups page lays them out on its calendar and list."""

    permission_classes = [IsClinicStaff]

    def get(self, request):
        qs = scope_branch(Pet.objects.select_related("customer__branch").filter(status=FOLLOW_UP), request.user,
                          field="customer__branch_id", requested_town=request.query_params.get("branch"))
        # ponytail: not paged; open follow-ups are a handful at a time. Page it if they ever reach the hundreds.
        return Response([follow_up_row(p) for p in qs.order_by(F("follow_up_date").asc(nulls_last=True), "pet_name")])


class FollowUpDone(APIView):
    """Close a patient's follow-up by hand, for example when the owner came back without the due service being
    billed, or will not come back. A visit that bills the due service closes it on its own."""

    permission_classes = [IsClinicStaff]

    def delete(self, request, pk):
        if not {"consult", "patients.edit"} & abilities(request.user):
            raise PermissionDenied("Your position cannot change follow-ups.")
        pet = scope_branch(Pet.objects.filter(pk=pk, status=FOLLOW_UP), request.user, field="customer__branch_id").first()
        if pet is None:
            raise NotFound()
        pet.status, pet.follow_up_note, pet.follow_up_date = "Active", None, None
        pet.save(update_fields=["status", "follow_up_note", "follow_up_date"])
        record(request, "followup.done", target=pet.pet_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DiagnosisList(APIView):
    """Diagnoses already on record, most used first, offered as suggestions in the consultation form so the same
    illness is written the same way each time (the illness forecast counts them by name)."""

    permission_classes = [IsClinicStaff]

    def get(self, request):
        names = (MedicalRecord.objects.exclude(diagnosis__isnull=True).exclude(diagnosis="")
                 .values_list("diagnosis", flat=True).annotate(n=Count("pk")).order_by("-n")[:200])
        return Response([HEALTHY] + [n for n in names if n.lower() != HEALTHY.lower()])


def remove_consultation(rec):
    """Delete a consultation together with the visit it billed and the products it sold (they go back on the
    shelf), so revenue and stock drop back as if it had never been entered. Call inside a transaction."""
    if rec.source_txn_id:
        ServiceTransaction.objects.filter(pk=rec.source_txn_id).delete()
    for sale_id in {i.get("saleId") for i in rec.availed_items or [] if isinstance(i, dict) and i.get("saleId")}:
        sale = Sale.objects.filter(pk=sale_id).first()
        if sale:
            undo_sale(sale, f"Returned: consultation {rec.record_id} deleted")
    rec.delete()


class ConsultationDetail(APIView):
    permission_classes = [IsAdmin]

    @transaction.atomic
    def delete(self, request, pk):
        rec = MedicalRecord.objects.filter(pk=pk).first()
        if rec is None:
            raise NotFound()
        record(request, "consultation.delete", target=rec.pk)
        remove_consultation(rec)
        return Response(status=status.HTTP_204_NO_CONTENT)


class BranchPriceInput(serializers.Serializer):
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, allow_null=True, required=False)
    cost = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, allow_null=True, required=False)


class SupplyInput(serializers.Serializer):
    productId = serializers.CharField(max_length=10)
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))


class ServiceInput(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    category = serializers.CharField(max_length=60)
    prices = serializers.DictField(child=BranchPriceInput(), required=False)  # {"Ibaan": {price, cost}, ...}
    supplies = SupplyInput(many=True, required=False)  # products one service uses up (deducted by the trigger)


def service_row(s, admin):
    row = {"id": s.service_id, "name": s.service_name, "category": s.category,
           "prices": {p.branch.town: None if p.unit_price is None else float(p.unit_price) for p in s.prices_}}
    if admin:  # costs and supplies are the owner's business
        row["costs"] = {p.branch.town: None if p.unit_capital is None else float(p.unit_capital) for p in s.prices_}
        row["supplies"] = [{"productId": u.product_id, "name": u.product.product_name, "quantity": float(u.qty_per_service)}
                           for u in s.supplies_]
    return row


def _services():
    return Service.objects.filter(is_active=True).order_by("category", "service_name").prefetch_related(
        Prefetch("servicebranchprice_set", queryset=ServiceBranchPrice.objects.select_related("branch"), to_attr="prices_"),
        Prefetch("serviceproductusage_set", queryset=ServiceProductUsage.objects.select_related("product"),
                 to_attr="supplies_"),
    )


def _save_service(service, d):
    """Name/category, then each branch price given, then the supply list (replaced as a whole when sent)."""
    name, category = d["name"].strip(), d["category"].strip().upper()
    clash = Service.objects.filter(service_name__iexact=name, is_active=True).exclude(pk=service.pk if service.pk else None)
    if clash.exists():
        raise serializers.ValidationError({"name": "A service with this name already exists."})
    service.service_name, service.category = name, category
    service.save()
    for town, pc in (d.get("prices") or {}).items():
        branch = branch_by_town(town)
        ServiceBranchPrice.objects.update_or_create(
            service=service, branch=branch, defaults={"unit_price": pc.get("price"), "unit_capital": pc.get("cost")})
    if "supplies" in d:
        wanted = {x["productId"]: x["quantity"] for x in d["supplies"]}
        known = set(Product.objects.filter(pk__in=wanted).values_list("pk", flat=True))
        if set(wanted) - known:
            raise serializers.ValidationError({"supplies": f"Unknown product: {', '.join(sorted(set(wanted) - known))}."})
        ServiceProductUsage.objects.filter(service=service).exclude(product_id__in=wanted).delete()
        for pid, qty in wanted.items():
            ServiceProductUsage.objects.update_or_create(service=service, product_id=pid, defaults={"qty_per_service": qty})


class ServiceCatalog(APIView):
    """GET: the clinic's services with each branch's price (staff and admin; costs and supplies for the admin).
    POST: the admin adds a service."""

    permission_classes = [IsClinicStaff]

    def get(self, request):
        admin = request.user.role == "admin"
        return Response([service_row(s, admin) for s in _services()])

    @transaction.atomic
    def post(self, request):
        if request.user.role != "admin":
            raise PermissionDenied("Only the admin manages services.")
        s = ServiceInput(data=request.data)
        s.is_valid(raise_exception=True)
        service = Service(service_id=next_id(Service, "service_id", "SRV-", 4))
        _save_service(service, s.validated_data)
        record(request, "service.create", target=service.service_id)
        return Response(service_row(_services().get(pk=service.pk), True), status=status.HTTP_201_CREATED)


class ServiceDetailView(APIView):
    """The admin edits or deletes a service. A service that past visits used cannot really be deleted (the sales
    history points at it), so it is retired instead: hidden from the catalog and pickers, kept for the records."""

    permission_classes = [IsAdmin]

    @transaction.atomic
    def put(self, request, pk):
        service = Service.objects.filter(pk=pk).first()
        if service is None:
            raise NotFound()
        s = ServiceInput(data=request.data)
        s.is_valid(raise_exception=True)
        _save_service(service, s.validated_data)
        record(request, "service.update", target=service.service_id)
        return Response(service_row(_services().get(pk=service.pk), True))

    @transaction.atomic
    def delete(self, request, pk):
        service = Service.objects.filter(pk=pk, is_active=True).first()
        if service is None:
            raise NotFound()
        if ServiceDetail.objects.filter(service=service).exists():
            service.is_active = False
            service.save(update_fields=["is_active"])
            record(request, "service.retire", target=service.service_id)
            return Response({"retired": True})
        service.delete()  # its branch prices and supply list go with it
        record(request, "service.delete", target=service.service_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------- staff accounts (admin only) ----------------

ADMIN_POSITION = "Admin"  # the one position that gives a full admin account; every other position is staff


def account_role(position):
    return User.ROLE_ADMIN if position == ADMIN_POSITION else User.ROLE_STAFF


def staff_row(st):
    user = getattr(st, "user", None)
    return {
        "id": st.staff_id,
        "name": st.staff_name,
        "address": st.address or "",
        "email": user.email if user else (st.email or ""),
        "mobile": st.mobile or "",
        "branch": st.branch.town,
        "position": st.role,
        "photo": user.photo if user and user.photo else st.photo,
        "role": "Admin" if user and user.role == User.ROLE_ADMIN else "Staff",
        "lastLogin": st.last_login.isoformat() if st.last_login else "Never",
        "hasLogin": bool(user),
    }


class StaffInput(serializers.Serializer):
    name = serializers.CharField(max_length=60)
    address = serializers.CharField(max_length=160, required=False, allow_blank=True)
    email = serializers.EmailField()
    mobile = serializers.CharField(max_length=30, required=False, allow_blank=True)
    branch = serializers.CharField()
    position = serializers.CharField(max_length=40)
    photo = serializers.CharField(required=False, allow_null=True, allow_blank=True, validators=[data_url])
    password = serializers.CharField(required=False, allow_blank=True)


def _validate_email_domain(email):
    if not email.lower().endswith("@ecovet.ph"):
        raise serializers.ValidationError({"email": "Staff emails must end in @ecovet.ph."})


def _validated_password(raw, user=None):
    try:
        validate_password(raw, user)
    except DjangoValidationError as e:
        raise serializers.ValidationError({"password": list(e.messages)})


def _staff_qs():
    return Staff.objects.select_related("branch", "user").filter(is_active=True).order_by("staff_id")


class StaffList(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        return Response([staff_row(s) for s in _staff_qs()])

    @transaction.atomic
    def post(self, request):
        s = StaffInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        email = d["email"].strip().lower()
        _validate_email_domain(email)
        if not d.get("password"):
            raise serializers.ValidationError({"password": "A password is required for a new account."})
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError({"email": "That email is already in use."})
        _validated_password(d["password"])
        branch = branch_by_town(d["branch"])
        st = Staff.objects.create(
            staff_id=next_id(Staff, "staff_id", "STF-", 3),
            branch=branch,
            staff_name=d["name"].strip(),
            role=d["position"],
            email=email,
            address=d.get("address") or None,
            mobile=d.get("mobile") or None,
            photo=d.get("photo") or None,
            is_active=True,
        )
        role = account_role(d["position"])
        User.objects.create_user(
            email=email, password=d["password"], name=st.staff_name, role=role,
            photo=d.get("photo") or None, staff=st,
        )
        record(request, "staff.create", target=st.staff_id,
               detail="admin access granted" if role == User.ROLE_ADMIN else "")
        return Response(staff_row(_staff_qs().get(pk=st.pk)), status=status.HTTP_201_CREATED)


class StaffDetail(APIView):
    permission_classes = [IsAdmin]

    def _get(self, pk):
        st = _staff_qs().filter(pk=pk).first()
        if st is None:
            raise NotFound()
        return st

    @transaction.atomic
    def put(self, request, pk):
        st = self._get(pk)
        s = StaffInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        email = d["email"].strip().lower()
        _validate_email_domain(email)
        role = account_role(d["position"])
        # Admins cannot lock themselves out, so the admin making this change always remains: there is always one left.
        if st.pk == request.user.staff_id and role != User.ROLE_ADMIN:
            raise serializers.ValidationError({"position": "You cannot remove your own admin access."})
        user = getattr(st, "user", None)
        if User.objects.filter(email=email).exclude(pk=user.pk if user else None).exists():
            raise serializers.ValidationError({"email": "That email is already in use."})
        st.staff_name = d["name"].strip()
        st.role = d["position"]
        st.email = email
        st.address = d.get("address") or None
        st.mobile = d.get("mobile") or None
        st.branch = branch_by_town(d["branch"])
        if "photo" in d:
            st.photo = d["photo"] or None
        st.save()
        if user is None:
            if not d.get("password"):
                raise serializers.ValidationError({"password": "Set a password to create this person's login."})
            _validated_password(d["password"])
            user = User.objects.create_user(
                email=email, password=d["password"], name=st.staff_name, role=role, staff=st
            )
        notes = []
        if user.role != role:
            notes.append("admin access granted" if role == User.ROLE_ADMIN else "admin access removed")
            user.role = role
            revoke_sessions(user)  # the old session ends with the old access
        user.email, user.name = email, st.staff_name
        if "photo" in d:
            user.photo = d["photo"] or None
        if d.get("password"):
            _validated_password(d["password"], user)
            user.set_password(d["password"])
            revoke_sessions(user)  # an admin reset signs that person out everywhere
            notes.append("password reset")
        user.save()
        record(request, "staff.update", target=st.staff_id, detail=", ".join(notes))
        return Response(staff_row(_staff_qs().get(pk=st.pk)))

    patch = put

    @transaction.atomic
    def delete(self, request, pk):
        # Deactivate instead of deleting so historical sales/consultations keep their attribution.
        st = self._get(pk)
        if st.pk == request.user.staff_id:
            raise serializers.ValidationError({"detail": "You cannot remove your own account."})
        st.is_active = False
        st.save(update_fields=["is_active"])
        User.objects.filter(staff=st).update(is_active=False)
        record(request, "staff.deactivate", target=st.staff_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class BranchList(APIView):
    def get(self, request):
        return Response(
            [
                {"id": b.branch_id, "name": b.branch_name, "town": b.town, "address": b.address}
                for b in Branch.objects.order_by("branch_id")
            ]
        )


class OwnPetInput(serializers.Serializer):
    petName = serializers.CharField(max_length=40)
    petSpecie = serializers.CharField(max_length=15)
    petBreed = serializers.CharField(max_length=40, required=False, allow_blank=True)
    petSex = serializers.CharField(max_length=10)
    petDob = serializers.DateField()
    petMarking = serializers.CharField(max_length=40, required=False, allow_blank=True)

    def validate_petDob(self, value):
        if value > date.today():
            raise serializers.ValidationError("The date of birth cannot be in the future.")
        return value


class MyPets(APIView):
    """The signed-in pet owner's own pets, each with its history (newest visit first).

    History merges two sources: consultations recorded in the app (medical_record) and the clinic's
    service transactions from the legacy data (each with its billed services)."""

    permission_classes = [IsCustomer]

    def get(self, request):
        records = Prefetch("records", queryset=MedicalRecord.objects.order_by("-record_date", "-record_id"))
        txns = Prefetch(
            "servicetransaction_set",
            queryset=ServiceTransaction.objects.order_by("-txn_date", "-service_txn_id").prefetch_related(
                "details__service"
            ),
        )
        pets = (
            Pet.objects.filter(customer_id=request.user.customer_id)
            .prefetch_related(records, txns)
            .order_by("pet_name")
        )
        return Response([_my_pet_row(p) for p in pets])

    @transaction.atomic
    def post(self, request):
        """The owner registers one of their own pets."""
        s = OwnPetInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        customer = request.user.customer
        pet = Pet(pet_id=next_id(Pet, "pet_id", f"PET-{branch_letter(customer.branch_id)}", 5), customer=customer,
                  status="Active", pet_name=d["petName"].strip(), species=d["petSpecie"], sex=d["petSex"],
                  breed=(d.get("petBreed") or "").strip(), date_of_birth=d["petDob"],
                  color_marking=(d.get("petMarking") or "").strip())
        pet.save()
        record(request, "pet.register", target=pet.pet_id)
        return Response(_my_pet_row(pet), status=status.HTTP_201_CREATED)


class MyReminders(APIView):
    """Things the owner should act on: a follow-up the vet asked for, and yearly vaccine boosters that are due
    (within 30 days, or overdue by up to a year). Newest concern first."""

    permission_classes = [IsCustomer]
    BOOSTER_DAYS = 365
    WARN_DAYS = 30
    LAPSED_DAYS = 365  # overdue by more than a year: the pet has likely moved on, so stop nagging

    def get(self, request):
        today = date.today()
        pets = {p.pet_id: p for p in Pet.objects.filter(customer_id=request.user.customer_id)}
        out = []

        latest = {}
        for r in MedicalRecord.objects.filter(pet_id__in=pets).order_by("record_date", "record_id"):
            latest[r.pet_id] = r  # ends on each pet's most recent record
        for pet_id, r in latest.items():
            pet = pets[pet_id]
            if r.follow_up and pet.status == FOLLOW_UP:  # still open: not yet availed or closed by the clinic
                due = pet.follow_up_date or r.record_date
                out.append({
                    "id": f"follow_up-{pet_id}", "kind": "follow_up", "petId": pet_id, "petName": pet.pet_name,
                    "title": "Follow-up visit needed", "dueDate": due.isoformat(),
                    "overdue": bool(pet.follow_up_date) and due < today,
                    "text": r.follow_up_note or "The vet asked you to bring your pet back for a check.",
                })

        last_vaccine = {}
        shots = (ServiceDetail.objects.filter(service_txn__pet_id__in=pets, service__category="VACCINES")
                 .exclude(service__service_name__icontains="CARD")  # a vaccination card is not a vaccine
                 .values_list("service_txn__pet_id", "service_txn__txn_date").order_by("service_txn__txn_date"))
        for pet_id, given in shots:
            last_vaccine[pet_id] = given
        for pet_id, given in last_vaccine.items():
            due = given + timedelta(days=self.BOOSTER_DAYS)
            if today - timedelta(days=self.LAPSED_DAYS) <= due <= today + timedelta(days=self.WARN_DAYS):
                out.append({
                    "id": f"vaccination-{pet_id}", "kind": "vaccination", "petId": pet_id,
                    "petName": pets[pet_id].pet_name, "title": "Vaccine booster due", "dueDate": due.isoformat(),
                    "overdue": due < today,
                    "text": f"{pets[pet_id].pet_name} was last vaccinated on {given:%b %d, %Y}. The yearly booster "
                            f"{'was due' if due < today else 'is due'} {due:%b %d, %Y}.",
                })
        out.sort(key=lambda r: r["dueDate"])
        return Response(out)


def _consultation_visit(r):
    return {
        "id": r.record_id,
        "date": r.record_date.isoformat(),
        "type": r.record_type or "Consultation",
        "diagnosis": r.diagnosis or "",
        "treatment": r.treatment or "",
        "services": r.services or "",
        "availedItems": r.availed_items or [],
        "totalPrice": float(r.total_price or 0),
        "weight": r.weight or "",
        "remarks": r.remarks or "",
        "followUp": r.follow_up,
        "followUpNote": r.follow_up_note or "",
        "followUpDate": r.follow_up_date.isoformat() if r.follow_up_date else "",
    }


def _service_visit(t):
    details = list(t.details.all())
    return {
        "id": t.service_txn_id,
        "date": t.txn_date.isoformat(),
        "type": "Clinic visit",
        "diagnosis": "",
        "treatment": "",
        "services": ", ".join(d.service.service_name for d in details),
        "availedItems": [],
        "totalPrice": float(t.total_amount or 0),
        "weight": f"{t.weight_kg.normalize():f} kg" if t.weight_kg else "",
        "remarks": "; ".join(d.remarks for d in details if d.remarks),
        "followUp": False,
        "followUpNote": "",
    }


def _my_pet_row(pet):
    records = list(pet.records.all())
    visits = [_consultation_visit(r) for r in records]
    # Transactions that were turned into records (seed_medical_records) are already listed above.
    seeded = {r.source_txn_id for r in records if r.source_txn_id}
    visits += [_service_visit(t) for t in pet.servicetransaction_set.all() if t.service_txn_id not in seeded]
    visits.sort(key=lambda v: (v["date"], v["id"]), reverse=True)
    return {
        "id": pet.pet_id,
        "name": pet.pet_name,
        "species": pet.species or "",
        "breed": pet.breed or "",
        "sex": pet.sex or "",
        "age": _age(pet.date_of_birth),
        "dob": pet.date_of_birth.isoformat() if pet.date_of_birth else "",
        "color": pet.color_marking or "",
        "status": pet.status,
        "followUpNote": pet.follow_up_note or "",
        "lastCheckup": visits[0]["date"] if visits else "",
        "visits": visits,
    }
