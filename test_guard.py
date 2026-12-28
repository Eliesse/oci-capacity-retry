import unittest
from types import SimpleNamespace as Obj

import guard


def vm(name="main", shape=guard.FREE_SHAPE, ocpus=2, memory=12, state="RUNNING"):
    return Obj(display_name=name, shape=shape, lifecycle_state=state,
               shape_config=Obj(ocpus=ocpus, memory_in_gbs=memory))


def volume(size, vpus=10):
    return Obj(size_in_gbs=size, vpus_per_gb=vpus)


class Instances(unittest.TestCase):
    def test_should_accept_the_free_instance(self):
        self.assertEqual(guard.judge_instances([vm()], "main"), [])

    def test_should_flag_only_the_second_instance_whatever_the_order(self):
        extra = vm("other", ocpus=1, memory=6)
        self.assertEqual(guard.judge_instances([extra, vm()], "main"), [extra])

    def test_should_flag_the_expected_instance_when_it_is_too_big_or_of_another_shape(self):
        for bad in (vm(ocpus=4, memory=24), vm(memory=24), vm(shape="VM.Standard.E5.Flex")):
            self.assertEqual(guard.judge_instances([bad], "main"), [bad])


    def test_should_accept_one_named_micro_next_to_the_main_instance(self):
        micro = vm("small", guard.FREE_MICRO_SHAPE, 1, 1)
        other = vm("other", guard.FREE_MICRO_SHAPE, 1, 1)
        self.assertEqual(guard.judge_instances([micro, vm(), other], "main", ["small"]), [other])
        self.assertEqual(guard.judge_instances([micro, other], "main", ["small", "other"]), [])
        self.assertEqual(guard.judge_instances([micro, micro], "main", ["small", "other"]), [micro])
        self.assertEqual(guard.judge_instances([micro], "main"), [micro])

    def test_should_flag_the_micro_name_on_another_shape(self):
        bad = vm("small", "VM.Standard.E5.Flex", 1, 8)
        self.assertEqual(guard.judge_instances([bad], "main", ["small"]), [bad])


class Stops(unittest.TestCase):
    def test_should_stop_only_the_extra_instance_without_a_charge(self):
        main, extra = vm(), vm("other")
        self.assertEqual(guard.to_stop({"instance-extra"}, [main, extra], [extra]), [extra])

    def test_should_stop_everything_running_on_a_charge(self):
        main, off = vm(), vm("other", state="STOPPED")
        self.assertEqual(guard.to_stop({"charge"}, [main, off], [off]), [main])

    def test_should_stop_nothing_when_a_check_failed_or_a_barrier_is_missing(self):
        codes = {"check-failed", "quota-missing", "storage-over", "resource-unknown"}
        self.assertEqual(guard.to_stop(codes, [vm()], []), [])


class Storage(unittest.TestCase):
    def test_should_follow_the_thresholds(self):
        cases = [([volume(100)], 0, set()), ([volume(194)], 3, set()), ([volume(195)], 0, {"storage-near"}),
                 ([volume(200)], 4, {"storage-near", "backups-near"}), ([volume(201)], 6, {"storage-over", "backups-over"}),
                 ([volume(100, vpus=20)], 0, {"storage-over"})]
        for volumes, backups, expected in cases:
            self.assertEqual(guard.judge_storage(volumes, backups), expected)


class Types(unittest.TestCase):
    def test_should_report_only_living_unknown_types(self):
        found = [Obj(resource_type="Vcn", lifecycle_state="AVAILABLE"), Obj(resource_type="App", lifecycle_state=None),
                 Obj(resource_type="LoadBalancer", lifecycle_state="ACTIVE"), Obj(resource_type="Vault", lifecycle_state="DELETED")]
        self.assertEqual(guard.judge_types(found), {"LoadBalancer"})


if __name__ == "__main__":
    unittest.main()
