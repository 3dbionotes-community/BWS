import os

from django.core.management.base import BaseCommand, CommandError

from api.dataPaths import EMV_LOCALRES_TABLE_FILE, LOCALRES_TABLE_FILE, VRS_DATA_DIR
from api.localres_table import combine, read_table, read_vrs_consensus, write_table


class Command(BaseCommand):
    """
    Combined local-resolution consensus table (consensus and rank endpoints).

    VRS first: the consensus of each VRS summary replaces the EMV row of the same map.
    EMV (frozen table) for the maps without a VRS consensus.
    Run it after copying new VRS entries (and after build_validation_tracks --vrs-source).
    """

    help = "Build the combined local-resolution consensus table from VRS summaries and the EMV table"

    def add_arguments(self, parser):
        parser.add_argument("--vrs-source", default=VRS_DATA_DIR,
                            help="VRS: folder with one subfolder per EMDB entry (EMD-xxxxx) (default: %(default)s)")
        parser.add_argument("--emv-table", default=EMV_LOCALRES_TABLE_FILE,
                            help="EMV global table, secondary source (default: %(default)s)")
        parser.add_argument("--out", default=LOCALRES_TABLE_FILE,
                            help="Output TSV (default: %(default)s)")

    def handle(self, *args, **options):
        vrs_source, emv_path, out = options["vrs_source"], options["emv_table"], options["out"]

        emv_table = None
        if os.path.exists(emv_path):
            emv_table = read_table(emv_path)
            self.stdout.write("EMV: %d entries (%d duplicate rows, %d invalid rows dropped)"
                              % (len(emv_table.rows), emv_table.duplicates, emv_table.skipped))
        else:
            self.stderr.write("EMV table not found: %s (VRS only)" % emv_path)

        vrs_rows = {}
        if os.path.isdir(vrs_source):
            vrs_rows, without = read_vrs_consensus(vrs_source)
            self.stdout.write("VRS: %d maps with consensus, %d summaries without consensus"
                              % (len(vrs_rows), without))
        else:
            self.stderr.write("VRS folder not found: %s" % vrs_source)

        if emv_table is None and not vrs_rows:
            raise CommandError("No data: nothing written")

        rows = combine(emv_table, vrs_rows)
        replaced = len(set(vrs_rows) & set(emv_table.rows)) if emv_table else 0
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        write_table(rows, out)
        self.stdout.write(self.style.SUCCESS(
            "Wrote %s: %d entries (VRS %d, of which %d replace EMV; EMV %d)"
            % (out, len(rows), len(vrs_rows), replaced, len(rows) - len(vrs_rows))))