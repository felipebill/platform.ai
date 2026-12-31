Feature: From an approved issue to a pull request

  Scenario: An approved issue becomes a pull request
    Given the platform is running with 2 workers
    When the owner adds the label "agent" to an issue
    Then the page of the run shows it as finished
    And the page links to the only pull request of the issue
