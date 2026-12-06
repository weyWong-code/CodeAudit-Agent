package demo;

public class Controller {
    private final UserService service = new UserServiceImpl();

    public String welcome(String name) {
        return service.greet(name);
    }
}
