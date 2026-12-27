"""Tests for A/B testing engine"""
import pytest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ab_testing.ab_engine import choose_model, log_ab_result


class TestABEngine:
    """Test A/B testing engine"""
    
    def test_choose_model_deterministic(self):
        """Test that same user_id gets same model"""
        model1 = choose_model(42)
        model2 = choose_model(42)
        model3 = choose_model(42)
        
        assert model1 == model2 == model3
    
    def test_choose_model_returns_valid_version(self):
        """Test that choose_model returns valid model version"""
        for user_id in range(100):
            model = choose_model(user_id)
            assert model in ["model_A", "model_B"]
    
    def test_choose_model_distribution(self):
        """Test that models are roughly evenly distributed"""
        counts = {"model_A": 0, "model_B": 0}
        
        for user_id in range(1000):
            model = choose_model(user_id)
            counts[model] += 1
        
        # Should be roughly 50/50
        ratio = counts["model_A"] / 1000
        assert 0.4 <= ratio <= 0.6
    

    def test_assignments_are_stable_but_tenant_scoped(self):
        assignments = {
            choose_model(user_id, tenant_id="tenant_1")
            for user_id in range(1, 1001)
        }
        assert assignments == {"model_A", "model_B"}
        assert choose_model(42, tenant_id="tenant_1") == choose_model(42, tenant_id="tenant_1")
        assert choose_model(1, tenant_id="tenant_1") != choose_model(1, tenant_id="tenant_2")

    def test_choose_model_does_not_mutate_global_random_state(self):
        import random

        random.seed(12345)
        before = random.getstate()
        choose_model(42, tenant_id="tenant_1")
        assert random.getstate() == before

    def test_results_are_written_to_separate_tenant_files(self, tmp_path, monkeypatch):
        from ab_testing.ab_engine import get_ab_results_path

        monkeypatch.chdir(tmp_path)
        log_ab_result(7, "model_A", "conversion", tenant_id="tenant_1")
        log_ab_result(7, "model_B", "bounce", tenant_id="tenant_2")

        tenant_one = get_ab_results_path("tenant_1").read_text(encoding="utf-8")
        tenant_two = get_ab_results_path("tenant_2").read_text(encoding="utf-8")
        assert tenant_one == "7,model_A,conversion\n"
        assert tenant_two == "7,model_B,bounce\n"

    def test_result_path_rejects_unsafe_tenant(self):
        from ab_testing.ab_engine import get_ab_results_path

        with pytest.raises(ValueError):
            get_ab_results_path("../other-tenant")

    def test_log_ab_result(self, tmp_path):
        """Test logging A/B result"""
        # Change to temp directory
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        
        try:
            os.makedirs("data", exist_ok=True)
            log_ab_result(1, "model_A", "conversion")
            
            # Check file was created
            assert os.path.exists("data/ab_results.csv")
            
            with open("data/ab_results.csv", "r") as f:
                content = f.read()
                assert "1,model_A,conversion" in content
        finally:
            os.chdir(original_cwd)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
