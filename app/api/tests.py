from django.test import TestCase
import os
import tempfile
import time
import json
from django.test import SimpleTestCase

from .localres_table import (combine, consensus_content, get_table, rank_content, read_table,
                             read_vrs_consensus, write_table)
from .validation_tracks import (build_pdb_document, get_chain_tracks, merge_vrs_maps, read_document,
                                read_vrs_values, scan_emv_dir, scan_vrs_dir, write_json_atomic,
                                HIDDEN_ALGORITHMS)

# Create your tests here.

TABLE = (
    "emd-0001\t2.0\t1.5\t2.5\n"
    "emd-0002\t3.0\t2.5\t3.5\n"
    "emd-0003\t4.0\t3.5\t4.5\n"
    "emd-0002\t3.2\t2.7\t3.7\n"  
    "emd-0004\tbad\t1\t2\n"     
    "emd-0005\t-1\t-1\t-1\n"     
    "\n"
)


class LocalResTableTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        self.tmp.write(TABLE)
        self.tmp.close()

    def tearDown(self):
        os.unlink(self.tmp.name)

    def test_rows_duplicates_and_invalid(self):
        table = read_table(self.tmp.name)
        self.assertEqual(sorted(table.rows), ["emd-0001", "emd-0002", "emd-0003"])
        self.assertEqual(table.duplicates, 1)
        self.assertEqual(table.skipped, 2)

    def test_last_row_wins(self):
        row = read_table(self.tmp.name).get("EMD-0002")
        self.assertEqual((row.median, row.quartile25, row.quartile75), (3.2, 2.7, 3.7))

    def test_missing_entry(self):
        self.assertIsNone(read_table(self.tmp.name).get("emd-9999"))

    def test_rank_same_definition_as_before(self):
        table = read_table(self.tmp.name)
        self.assertEqual(table.rank(2.0), 33)
        self.assertEqual(table.rank(3.2), 66)
        self.assertEqual(table.rank(4.0), 100)
        self.assertEqual(table.rank(1.0), 0)

    def test_cache_reloads_when_file_changes(self):
        first = get_table(self.tmp.name)
        self.assertIs(get_table(self.tmp.name), first)
        with open(self.tmp.name, "a") as f:
            f.write("emd-0006\t5.0\t4.5\t5.5\n")
        future = time.time() + 10
        os.utime(self.tmp.name, (future, future))
        self.assertIn("emd-0006", get_table(self.tmp.name).rows)


def _atom(serial, name, residue, chain, number, value):
    """One ATOM line with the value in columns 55-60 (as in EMV .aa.pdb files)."""
    return "ATOM  %5d %-4s %3s %1s%4d    %8.3f%8.3f%8.3f%6.2f%6.2f           C\n" % (
        serial, " " + name if len(name) < 4 else name, residue, chain, number, 0, 0, 0, value, 0)


class ValidationTracksTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "src")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        self._write("emd-11328/6zow.deepres.aa.pdb", [
            ("N", "ALA", "A", 27, 9.9), ("CA", "ALA", "A", 27, 3.95), ("CB", "ALA", "A", 27, 8.8),
            ("CA", "GLY", "A", 28, 1.2),   # below the 1.5 threshold: not used for minVal
            ("CA", "SER", "B", 1, 4.5),
            ("N", "CAS", "B", 2, 9.0),     # residue name contains "CA": not a CA atom
            ("CA", "CAS", "B", 2, 5.0),
        ])
        self._write("emd-11328/6zow.mapq.aa.pdb", [("CA", "ALA", "A", 27, 0.7)])
        self._write("emd-11328/6zow.fscqR.aa.pdb", [("CA", "ALA", "A", 27, 0.1)])  # ignored variant
        self._write("emd-27146/8d2q.fscq.aa.pdb", [("CA", "ALA", "A", 1, 0.1)])
        self._write("emd-29511/8d2q.fscq.aa.pdb", [("CA", "ALA", "A", 1, 0.2)])
        self._write("emd-29511/8d2q.daq.aa.pdb", [("CA", "ALA", "A", 1, 0.3), ("CA", "ALA", "C", 1, 0.4)])
        for pdb, maps in scan_emv_dir(self.src).items():
            write_json_atomic(build_pdb_document(pdb, maps), os.path.join(self.out, pdb + ".json"))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, relpath, rows):
        path = os.path.join(self.src, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("".join(_atom(i, *row) for i, row in enumerate(rows, start=1)))

    def test_scan(self):
        found = scan_emv_dir(self.src)
        self.assertEqual(sorted(found["6zow"]["emd-11328"]), ["deepres", "mapq"])
        self.assertEqual(sorted(found["8d2q"]), ["emd-27146", "emd-29511"])

    def test_only_ca_atoms_in_viewer_format_and_order(self):
        tracks = get_chain_tracks(self.out, "6ZOW", "A")
        self.assertEqual([t["algorithm"] for t in tracks], ["deepres", "mapq"])
        deepres = tracks[0]
        self.assertEqual(list(deepres), ["chain", "data", "minVal", "maxVal", "algorithm", "algoType"])
        self.assertEqual(deepres["data"], [{"begin": "27", "value": 3.95}, {"begin": "28", "value": 1.2}])
        self.assertEqual((deepres["minVal"], deepres["maxVal"]), (3.95, 3.95))
        chain_b = get_chain_tracks(self.out, "6zow", "B")[0]["data"]
        self.assertEqual(chain_b, [{"begin": "1", "value": 4.5}, {"begin": "2", "value": 5.0}])

    def test_default_map_has_most_algorithms(self):
        with open(os.path.join(self.out, "8d2q.json")) as f:
            doc = json.load(f)
        self.assertEqual(doc["default_emdb"], "emd-29511")
        self.assertEqual(sorted(doc["maps"]), ["emd-27146", "emd-29511"])

    def test_missing(self):
        self.assertIsNone(get_chain_tracks(self.out, "6zow", "Z"))
        self.assertIsNone(get_chain_tracks(self.out, "1abc", "A"))

    def test_hidden_algorithms_kept_in_file_but_not_served(self):
        self.assertIn("daq", HIDDEN_ALGORITHMS)
        with open(os.path.join(self.out, "8d2q.json")) as f:
            doc = json.load(f)
        in_file = [t["algorithm"] for t in doc["maps"]["emd-29511"]["A"]]
        self.assertEqual(in_file, ["fscq", "daq"])
        served = get_chain_tracks(self.out, "8d2q", "A")
        self.assertEqual([t["algorithm"] for t in served], ["fscq"])
        self.assertIsNone(get_chain_tracks(self.out, "8d2q", "C"))  # only DAQ: nothing to serve


def _vrs_json(chains):
    """VRS per-residue JSON: {chain: [(residue number, value)]}."""
    return {"resource": "test (VRS)", "entry": {}, "chains": [
        {"name": name, "seqData": [{"resSeqName": "ALA", "resSeqNumber": n, "scoreValue": v} for n, v in residues]}
        for name, residues in chains.items()]}


class VrsTracksTests(SimpleTestCase):
    """EMV documents built once; VRS merged into them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.emv = os.path.join(self.tmp.name, "emv")
        self.vrs = os.path.join(self.tmp.name, "vrs")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        # EMV, 7ap8 with two maps
        self._emv("emd-11850/7ap8.deepres.aa.pdb", [("CA", "ALA", "A", 2, 9.0)])
        self._emv("emd-11850/7ap8.fscq.aa.pdb", [("CA", "ALA", "A", 2, 0.1)])
        self._emv("emd-11851/7ap8.deepres.aa.pdb", [("CA", "ALA", "A", 2, 5.0)])
        self._emv("emd-11851/7ap8.monores.aa.pdb", [("CA", "ALA", "A", 2, 5.5)])
        for pdb, maps in scan_emv_dir(self.emv).items():
            write_json_atomic(build_pdb_document(pdb, maps), os.path.join(self.out, pdb + ".json"))
        # VRS: emd-11850 and emd-11851 replace EMV (11851 even without MonoRes); emd-11852 is new
        self._vrs("EMD-11850", "7ap8", {
            "deepRes": ("XmippProtDeepRes_EMD-11850_7ap8.json", {"A": [(2, 3.8), (1269, 3.23)], "N": [(45, 4.99)]}),
            "MapQ": ("emd_11850_pdb_7ap8_emv_mapq.json", {"A": [(2, 0.53)]}),
        }, missing={"FSCQ": "XmippProtValFit_EMD-11850_7ap8.json"})
        self._vrs("EMD-11851", "7ap8", {"deepRes": ("XmippProtDeepRes_EMD-11851_7ap8.json", {"A": [(2, 4.0)]})})
        self._vrs("EMD-11852", "7ap8", {"deepRes": ("XmippProtDeepRes_EMD-11852_7ap8.json", {"A": [(2, 4.1)]})})
        self.found = scan_vrs_dir(self.vrs)
        self.doc = merge_vrs_maps(read_document(self.out, "7ap8"), "7ap8", self.found["7ap8"])

    def tearDown(self):
        self.tmp.cleanup()

    def _emv(self, relpath, rows):
        path = os.path.join(self.emv, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("".join(_atom(i, *row) for i, row in enumerate(rows, start=1)))

    def _json(self, relpath, doc):
        path = os.path.join(self.vrs, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f)

    def _vrs(self, entry, pdb, tracks, missing=None):
        for fname, chains in tracks.values():
            self._json(os.path.join(entry, fname), _vrs_json(chains))
        listed = {track: fname for track, (fname, _) in tracks.items()}
        listed.update(missing or {})
        self._json(os.path.join(entry, "%s_%s_bws_summary.json" % (entry, pdb)),
                   {"emdb": entry, "pdb": pdb, "tracks": listed})

    def test_read_vrs_values(self):
        path = os.path.join(self.tmp.name, "old_style.json")
        with open(path, "w") as f:
            json.dump({"chains": [{"name": "A ", "seqData": [  # old EMV style: padded chain and text values
                {"resSeqName": "ALA", "resSeqNumber": "  2", "scoreValue": "  0.77"},
                {"resSeqName": "SER", "resSeqNumber": 3, "scoreValue": None}]}]}, f)  # skipped
        self.assertEqual(read_vrs_values(path), {"A": [("2", 0.77)]})

    def test_scan_uses_summary_and_skips_missing_files(self):
        self.assertEqual(sorted(self.found["7ap8"]["emd-11850"]), ["deepres", "mapq"])

    def test_vrs_replaces_the_whole_map(self):
        algorithms = [t["algorithm"] for t in self.doc["maps"]["emd-11850"]["A"]]
        self.assertEqual(algorithms, ["deepres", "mapq"])  # EMV fscq is not mixed in
        self.assertEqual(self.doc["maps"]["emd-11850"]["A"][0]["data"],
                         [{"begin": "2", "value": 3.8}, {"begin": "1269", "value": 3.23}])
        self.assertEqual(self.doc["maps"]["emd-11850"]["N"][0]["data"], [{"begin": "45", "value": 4.99}])

    def test_vrs_replaces_even_with_fewer_algorithms(self):
        algorithms = [t["algorithm"] for t in self.doc["maps"]["emd-11851"]["A"]]
        self.assertEqual(algorithms, ["deepres"])  # EMV monores dropped: VRS criterion
        self.assertEqual(self.doc["maps"]["emd-11851"]["A"][0]["data"], [{"begin": "2", "value": 4.0}])

    def test_sources_new_map_and_default(self):
        self.assertEqual(self.doc["sources"], {"emd-11850": "VRS", "emd-11851": "VRS", "emd-11852": "VRS"})
        self.assertEqual(self.doc["default_emdb"], "emd-11850")  # most algorithms
        self.assertEqual(self.doc["source"], "VRS")

    def test_merge_again_and_old_documents_without_sources(self):
        old = read_document(self.out, "7ap8")
        del old["sources"]  # documents built before VRS
        doc = merge_vrs_maps(old, "7ap8", self.found["7ap8"])
        self.assertEqual(doc["sources"]["emd-11850"], "VRS")
        again = merge_vrs_maps(doc, "7ap8", self.found["7ap8"])
        self.assertEqual(again["maps"], doc["maps"])

    def test_pdb_only_in_vrs(self):
        doc = merge_vrs_maps(None, "9xyz", {"emd-1": {"deepres": self.found["7ap8"]["emd-11852"]["deepres"]}})
        self.assertEqual((doc["sources"], doc["default_emdb"]), ({"emd-1": "VRS"}, "emd-1"))


def _summary(emdb, pdb, consensus, date="2026-12-11", sampling=1.0):
    return {"summary_version": 2, "source": "VRS", "emdb": emdb, "pdb": pdb, "date": date,
            "sampling": sampling, "consensus": consensus, "tracks": {}}


class CombinedLocalResTableTests(SimpleTestCase):
    """VRS consensus first, EMV table for the rest; one ranking for both."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.emv_path = os.path.join(self.tmp.name, "emv.csv")
        with open(self.emv_path, "w") as f:
            f.write(TABLE)
        self.vrs = os.path.join(self.tmp.name, "vrs")
        # emd-0002: VRS replaces EMV
        self._summary("EMD-0002", "1abc", {"median": 2.6, "q25": 2.1, "q75": 3.1,
                                           "methods": ["blocRes", "deepRes", "monoRes"], "n_methods": 3})
        # emd-0003: VRS without consensus (no .atom.pdb yet): EMV kept
        self._summary("EMD-0003", "2abc", None)
        # emd-0007: only in VRS, two models: the one with more methods wins, even if older
        self._summary("EMD-0007", "3abc", {"median": 5.0, "q25": 4.0, "q75": 6.0, "methods": ["deepRes"]},
                      date="2026-12-01")
        self._summary("EMD-0007", "4abc", {"median": 4.5, "q25": 4.0, "q75": 5.0,
                                           "methods": ["deepRes", "monoRes"], "n_methods": 2},
                      date="2026-11-01")
        # emd-0008: same number of methods: the most recent wins
        self._summary("EMD-0008", "5abc", {"median": 3.0, "q25": 2.0, "q75": 4.0, "methods": ["deepRes"]},
                      date="2026-10-01")
        self._summary("EMD-0008", "6abc", {"median": 3.3, "q25": 2.3, "q75": 4.3, "methods": ["monoRes"]},
                      date="2026-12-01")
        # unreadable summary: skipped
        os.makedirs(os.path.join(self.vrs, "EMD-0009"))
        with open(os.path.join(self.vrs, "EMD-0009", "EMD-0009_7abc_bws_summary.json"), "w") as f:
            f.write("{not json")

        self.emv_table = read_table(self.emv_path)
        self.vrs_rows, self.without = read_vrs_consensus(self.vrs)
        self.out = os.path.join(self.tmp.name, "combined.tsv")
        write_table(combine(self.emv_table, self.vrs_rows), self.out)
        self.table = read_table(self.out)

    def tearDown(self):
        self.tmp.cleanup()

    def _summary(self, emdb, pdb, consensus, **kwargs):
        os.makedirs(os.path.join(self.vrs, emdb), exist_ok=True)
        with open(os.path.join(self.vrs, emdb, "%s_%s_bws_summary.json" % (emdb, pdb)), "w") as f:
            json.dump(_summary(emdb, pdb, consensus, **kwargs), f)

    def test_emv_table_still_readable_and_defaults_to_emv(self):
        row = self.emv_table.get("emd-0001")
        self.assertEqual((row.source, row.date, row.methods), ("EMV", None, ()))
        self.assertEqual(self.emv_table.row_date(row), self.emv_table.date)

    def test_vrs_rows_and_choice_between_models(self):
        self.assertEqual(sorted(self.vrs_rows), ["emd-0002", "emd-0007", "emd-0008"])
        self.assertEqual(self.without, 1)
        self.assertEqual(self.vrs_rows["emd-0007"].pdb, "4abc")  # more methods
        self.assertEqual(self.vrs_rows["emd-0008"].pdb, "6abc")  # same methods, more recent
        self.assertEqual(self.vrs_rows["emd-0008"].n_methods, 1)  # from "methods" if n_methods missing

    def test_combined_table(self):
        self.assertEqual(self.table.sources, {"EMV": 2, "VRS": 3})  # emd-0001, 0003 / 0002, 0007, 0008
        vrs = self.table.get("EMD-0002")
        self.assertEqual((vrs.source, vrs.median, vrs.quartile25, vrs.quartile75), ("VRS", 2.6, 2.1, 3.1))
        self.assertEqual((vrs.methods, vrs.n_methods, vrs.sampling, vrs.pdb, vrs.date),
                         (("blocRes", "deepRes", "monoRes"), 3, 1.0, "1abc", "2026-12-11"))
        emv = self.table.get("emd-0003")
        self.assertEqual((emv.source, emv.median, emv.date), ("EMV", 4.0, self.emv_table.date))
        self.assertEqual(self.table.duplicates + self.table.skipped, 0)

    def test_consensus_response(self):
        vrs = consensus_content("emd-0002", self.table.get("emd-0002"), self.table,
                                emv_stats={"data": {"sampling": 9.9}})  # ignored for VRS rows
        self.assertEqual((vrs["source"], vrs["resource"]), ("VRS", "VRS-LocalResolution-Consensus"))
        self.assertEqual(vrs["data"]["sampling"], 1.0)
        self.assertEqual(vrs["data"]["metrics"][0], {"resolutionMedian": 2.6, "unit": "Angstrom"})
        self.assertEqual((vrs["data"]["n_methods"], vrs["entry"]["model"], vrs["entry"]["date"]),
                         (3, "1abc", "2026-12-11"))
        self.assertIsInstance(vrs["software_version"], str)  # required by the viewer
        emv = consensus_content("emd-0003", self.table.get("emd-0003"), self.table,
                                emv_stats={"software_version": "0.7.2", "data": {"sampling": 1.05},
                                           "warnings": ["w"]})
        self.assertEqual((emv["source"], emv["data"]["sampling"], emv["warnings"]), ("EMV", 1.05, ["w"]))
        self.assertNotIn("sampling", consensus_content("emd-0001", self.table.get("emd-0001"),
                                                       self.table)["data"])

    def test_rank_over_both_sources(self):
        rank = rank_content("emd-0002", self.table.get("emd-0002"), self.table)
        # medians: 2.0 (EMV), 2.6 (VRS), 3.3 (VRS), 4.0 (EMV), 4.5 (VRS)
        self.assertEqual(rank["data"]["rank"], 40)
        self.assertEqual(rank["data"]["n_entries"], 5)
        self.assertEqual(rank["data"]["n_entries_by_source"], {"EMV": 2, "VRS": 3})
        self.assertEqual(rank["source"], "VRS")